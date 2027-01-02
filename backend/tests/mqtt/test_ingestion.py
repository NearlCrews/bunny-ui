"""Isolated PostgreSQL acceptance for durable MQTT admission and projection."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.observations import IdempotencyConflict, WorkReceipt, utc_now
from bunnyui.domain.positions import select_position
from bunnyui.domain.sources import SourceError, mesh_node_id
from bunnyui.domain.workspace import (
    ReplayBatch,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
)
from bunnyui.storage.ingestion import (
    PostgresIngestionRepository,
    decode_observation,
    encode_observation,
    project_observation,
    read_ingestion,
)
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui.storage.sources import PostgresSourceRepository
from process_accounts import open_days
from sqlalchemy import delete, func, select, text

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
QUERY = WorkspaceQuery(range=TimeRange(NOW - timedelta(days=2), NOW + timedelta(days=2)))


def observation(at: datetime = NOW) -> MeshObservation:
    return MeshObservation(
        received_at=at,
        native_sender=0x12345678,
        native_destination=0xFFFFFFFF,
        packet_id=42,
        gateway_id=0x87654321,
        channel="Fictional",
        packet_type="text_message",
        port=1,
        decode_state="decoded_by_gateway",
        authenticity="broker_reported",
        ingest_class="live",
        via_mqtt=False,
        hop_start=3,
        hop_limit=3,
        rssi_dbm=-90.0,
        snr_db=7.5,
        fingerprint="a" * 64,
        fingerprint_kind="decoded_payload",
        notes=("mqtt_gateway_claim_unverified", "snr_presence_implicit"),
    )


def delivery(
    id: str, data: MeshObservation, *, source: str = "fictional-source", delayed: bool = False
) -> IngestionDelivery:
    return IngestionDelivery(source, 7, 7, "fictional-network", id, data, delayed)


def seed(database: Database, *, second_source: bool = False) -> PostgresIngestionRepository:
    with database.session() as session:
        session.add_all(
            [
                NetworkRow(id="fictional-network", name="Fictional network", protocol="meshtastic"),
                NetworkRow(
                    id="other-network", name="Other fictional network", protocol="meshtastic"
                ),
            ]
        )
        session.flush()
        for id in ("fictional-source", "second-source") if second_source else ("fictional-source",):
            session.add(
                SourceConfigurationRow(
                    id=id,
                    network_id="fictional-network",
                    revision=1,
                    generation=7,
                    client_id=f"fictional-{id}",
                    settings={"name": id, "enabled": True},
                    secret_key_id=None,
                    secret_ciphertext=None,
                )
            )
            session.add(
                SourceGenerationRow(
                    source_id=id,
                    generation=7,
                    network_id="fictional-network",
                    revision=1,
                    started_at=NOW - timedelta(days=2),
                )
            )
    return PostgresIngestionRepository(database)


def apply(
    database: Database, repository: PostgresIngestionRepository, item: IngestionDelivery
) -> dict[str, str | bool | int]:
    receipt = repository.append(item)
    with database.session() as session:
        work = session.get(CommittedWork, UUID(receipt.work_id))
        assert work is not None
        open_days(session, (item.observation.received_at.date(),))
        result = project_observation(session, work.payload)
        work.processed_at = utc_now()
        return result


def read(database: Database) -> ReplayBatch:
    with database.session("REPEATABLE READ") as session:
        return read_ingestion(session, QUERY)


def test_admission_commits_receipt_and_work_before_any_visible_projection(
    database: Database,
) -> None:
    repository = seed(database)
    result = repository.append(delivery("first", observation()))
    with database.session() as session:
        assert session.get(IngestionReceiptRow, result.work_id) is not None
        work = session.get(CommittedWork, UUID(result.work_id))
        assert work is not None and work.payload == {"receipt_id": result.work_id}
        assert session.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 0
        assert session.scalar(select(func.count()).select_from(LogicalPacketRow)) == 0
        assert session.scalar(select(func.count()).select_from(NodeProjection)) == 0
    assert apply(database, repository, delivery("first", observation()))["status"] == "projected"
    assert len(read(database).receptions) == 1
    assert apply(database, repository, delivery("first", observation()))["status"] == "duplicate"


def test_concurrent_receipt_retry_preserves_separate_legitimate_deliveries(
    database: Database,
) -> None:
    repository = seed(database)
    item = delivery("same-receipt", observation())

    def append_copy(_index: int) -> WorkReceipt:
        return repository.append(item)

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(append_copy, range(8)))
    assert len({receipt.work_id for receipt in receipts}) == 1
    assert sum(not receipt.duplicate for receipt in receipts) == 1
    apply(database, repository, item)
    apply(database, repository, delivery("other-receipt", observation()))
    result = read(database)
    assert len(result.receptions) == 2 and len(result.packets) == 1
    with pytest.raises(IdempotencyConflict):
        repository.append(replace(item, observation=replace(item.observation, packet_id=43)))


def test_enqueue_failure_rolls_back_receipt_insert(database: Database) -> None:
    repository = seed(database)
    item = delivery("retry-after-crash", observation())
    receipt = repository.append(item)
    with database.session() as session:
        session.execute(
            delete(IngestionReceiptRow).where(IngestionReceiptRow.id == receipt.work_id)
        )
    # The existing work's unique ID forces failure after the attempted receipt insert.
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        repository.append(item)
    with database.session() as session:
        assert session.get(IngestionReceiptRow, receipt.work_id) is None


@pytest.mark.parametrize("change", ["generation", "revision", "disabled", "origin", "network"])
def test_fencing_rejects_stale_or_mismatched_receipts_without_partial_writes(
    database: Database, change: str
) -> None:
    repository = seed(database)
    item = delivery("stale", observation())
    with database.session() as session:
        source = session.get(SourceConfigurationRow, item.source_id)
        assert source is not None
        if change == "generation":
            source.generation = 8
        elif change == "revision":
            source.revision = 2
        elif change == "disabled":
            source.settings = {"enabled": False}
    if change == "origin":
        item = replace(item, origin_generation=6)
    if change == "network":
        item = replace(item, network_id="other-network")
    with pytest.raises(SourceError, match="ingestion_fenced"):
        repository.append(item)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 0
        assert session.scalar(select(func.count()).select_from(CommittedWork)) == 0


def test_new_generation_replays_old_network_and_commit_before_ack_retry_once(
    database: Database,
) -> None:
    repository = seed(database)
    original = delivery("spooled", observation(NOW - timedelta(hours=1)))
    with database.session() as session:
        source = session.get(SourceConfigurationRow, original.source_id)
        assert source is not None
        source.generation, source.revision, source.network_id = 8, 2, "other-network"
        session.add(
            SourceGenerationRow(
                source_id=source.id,
                generation=8,
                network_id="other-network",
                revision=2,
                started_at=NOW,
            )
        )
    with pytest.raises(SourceError, match="ingestion_fenced"):
        repository.append(original)
    replay = replace(original, generation=8, delayed=True)
    apply(database, repository, replay)
    assert repository.append(replay).duplicate
    result = read(database)
    assert len(result.receptions) == 1
    assert result.receptions[0].ingest_class == "delayed"
    assert result.receptions[0].received_at == original.observation.received_at
    assert result.packets[0].network_id == "fictional-network"
    with database.session() as session:
        receipt = session.scalar(select(IngestionReceiptRow))
        assert receipt is not None and receipt.origin_generation == 7
        assert receipt.generation == 8


def test_restore_epoch_and_unknown_origin_are_quarantinable_without_blocking_new_traffic(
    database: Database,
) -> None:
    repository = seed(database)
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        epoch = str(state.epoch)
    item = replace(delivery("spooled", observation()), delayed=True, restore_epoch=epoch)
    with pytest.raises(SourceError, match="ingestion_restore_epoch"):
        repository.append(replace(item, restore_epoch="previous-restore-epoch"))
    with pytest.raises(SourceError, match="ingestion_origin_unknown"):
        repository.append(replace(item, origin_generation=20))
    with pytest.raises(SourceError, match="ingestion_fenced"):
        repository.append(replace(item, generation=6, restore_epoch="previous-restore-epoch"))
    assert not repository.append(replace(item, receipt_id="fresh", delayed=False)).duplicate
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 1
        assert session.scalar(select(func.count()).select_from(CommittedWork)) == 1


@pytest.mark.parametrize("order", [("A", "B", "C"), ("B", "C", "A")])
def test_cross_midnight_late_anchor_reclassifies_possible_replay_independent_of_project_order(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    midnight = NOW.replace(hour=0)
    first = replace(
        observation(midnight - timedelta(minutes=5)),
        packet_type="nodeinfo",
        port=4,
        node_claim=NodeClaim(0x12345678, "Older fictional name"),
    )
    later = replace(
        observation(midnight + timedelta(minutes=3)),
        decode_state="encrypted_no_matching_key",
        packet_type="encrypted",
        port=None,
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
        ciphertext=b"fictional opaque bytes",
    )
    final = replace(later, received_at=midnight + timedelta(minutes=6))
    items = {
        "A": delivery("A", first, delayed=True),
        "B": delivery("B", later),
        "C": delivery("C", final),
    }
    existing_id: str | bool | int | None = None
    for name in order:
        result = apply(database, repository, items[name])
        if name == "B":
            existing_id = result["packet_id"]
    result = read(database)
    assert len(result.packets) == 1
    by_time = sorted(result.receptions, key=lambda row: row.received_at)
    assert [row.counts_as_traffic for row in by_time] == [True, True, False]
    assert all("packet_id_reused" not in packet.provenance for packet in result.packets)
    if order[0] == "B":
        assert result.packets[0].id == existing_id
    with database.session() as session:
        key = session.scalar(select(PacketKeyRow))
        assert key is not None and key.first_received_at == first.received_at
        history = list(
            session.scalars(
                select(ObservationHistoryRow).order_by(ObservationHistoryRow.received_at)
            )
        )
        assert [row.possible_replay for row in history] == [False, False, True]
        assert "possible_replay" in history[-1].notes
        partition_names = set(
            session.execute(
                text("SELECT tableoid::regclass::text FROM observation_history")
            ).scalars()
        )
        assert any(name.endswith("20261222") for name in partition_names)
        assert any(name.endswith("20261223") for name in partition_names)


@pytest.mark.parametrize("retained_first", [True, False])
def test_retained_copies_never_anchor_count_signal_or_turn_live_after_spool(
    database: Database, retained_first: bool
) -> None:
    repository = seed(database)
    live = observation(NOW - timedelta(minutes=5))
    retained = replace(
        live,
        received_at=NOW - timedelta(minutes=6) if retained_first else NOW,
        ingest_class="retained",
        snr_db=30,
    )
    copies = [delivery("retained", retained, delayed=True), delivery("live", live)]
    if not retained_first:
        copies.reverse()
    for item in copies:
        apply(database, repository, item)
    result = read(database)
    assert len(result.packets) == 1 and len(result.receptions) == 2
    assert sum(row.counts_as_traffic for row in result.receptions) == 1
    assert (
        next(row for row in result.receptions if not row.counts_as_traffic).ingest_class
        == "retained"
    )
    assert len(result.links) == 1 and result.links[0].observed_at == live.received_at
    assert result.links[0].snr_db == 7.5
    with database.session() as session:
        key = session.scalar(select(PacketKeyRow))
        assert key is not None and key.first_received_at == live.received_at


def test_map_report_never_creates_traffic_anchor_or_gateway_signal(database: Database) -> None:
    repository = seed(database)
    report = replace(
        observation(),
        is_map_report=True,
        ingest_class="map_report",
        position=PositionSample(10, 20, 15, origin="map_report"),
    )
    apply(database, repository, delivery("map", report, delayed=True))
    result = read(database)
    assert not result.receptions[0].counts_as_traffic and not result.links
    assert result.positions[0].origin == "map_report"
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(PacketKeyRow)) == 0


@pytest.mark.parametrize("missing", ["sender", "packet_id"])
def test_missing_sender_or_packet_id_never_merges(database: Database, missing: str) -> None:
    repository = seed(database)
    data = (
        replace(observation(), native_sender=None)
        if missing == "sender"
        else replace(observation(), packet_id=0)
    )
    apply(database, repository, delivery("one", data))
    apply(database, repository, delivery("two", data))
    result = read(database)
    assert len(result.packets) == 2 and sum(row.counts_as_traffic for row in result.receptions) == 2


def test_anchored_window_does_not_slide_and_changed_comparable_payload_is_reuse(
    database: Database,
) -> None:
    repository = seed(database)
    first = observation()
    for id, seconds, digest in [
        ("first", 0, "a"),
        ("inside", 540, "a"),
        ("outside", 660, "a"),
        ("changed", 720, "c"),
    ]:
        apply(
            database,
            repository,
            delivery(
                id,
                replace(
                    first, received_at=NOW + timedelta(seconds=seconds), fingerprint=digest * 64
                ),
            ),
        )
    result = read(database)
    assert len(result.packets) == 2
    assert sum(row.counts_as_traffic for row in result.receptions) == 3
    assert any("packet_id_reused" in row.provenance for row in result.packets)


def test_collision_is_visible_but_mutating_neighbor_payload_is_exempt(database: Database) -> None:
    repository = seed(database)
    first = observation()
    apply(database, repository, delivery("first", first))
    apply(database, repository, delivery("collision", replace(first, fingerprint="c" * 64)))
    neighbor = replace(first, packet_id=43, packet_type="neighborinfo", port=71)
    apply(database, repository, delivery("neighbor-first", neighbor))
    apply(
        database, repository, delivery("neighbor-mutated", replace(neighbor, fingerprint="d" * 64))
    )
    result = read(database)
    assert (
        "suspected_collision"
        in next(row for row in result.packets if row.packet_id == 42).provenance
    )
    assert (
        "suspected_collision"
        not in next(row for row in result.packets if row.packet_id == 43).provenance
    )


def test_node_history_does_not_let_late_name_replace_new_metadata_and_keys_stay_unverified(
    database: Database,
) -> None:
    repository = seed(database)
    fresh = replace(
        observation(),
        packet_type="nodeinfo",
        node_claim=NodeClaim(0x12345678, "New fictional name", public_key=b"a" * 32),
        position=PositionSample(10, 20, 32),
        telemetry=(TelemetryValue("voltage", 3.3, "V"),),
    )
    old = replace(
        fresh,
        received_at=NOW - timedelta(hours=1),
        packet_id=43,
        node_claim=NodeClaim(0x12345678, "Old fictional name", public_key=b"b" * 32),
        position=PositionSample(11, 21, 32),
        telemetry=(TelemetryValue("voltage", 2.9, "V"),),
    )
    apply(database, repository, delivery("fresh", fresh))
    apply(database, repository, delivery("old", old, delayed=True))
    with database.session() as session:
        node = session.get(NodeProjection, mesh_node_id("fictional-network", 0x12345678))
        identity = session.get(NodeIdentityRow, mesh_node_id("fictional-network", 0x12345678))
        assert node is not None and node.name == "New fictional name"
        assert identity is not None and identity.identity_state == "conflicted"
        assert identity.public_key == b"a" * 32 and "public_key_claim_conflict" in identity.notes
        assert identity.metrics[0]["value"] == 3.3
    assert len(read(database).positions) == 2


@pytest.mark.parametrize("retained_first", [False, True])
def test_retained_metadata_fills_only_unknown_attributes_without_refreshing_live_age(
    database: Database, retained_first: bool
) -> None:
    repository = seed(database)
    native = 0x12345678
    node_id = mesh_node_id("fictional-network", native)
    live = replace(
        observation(),
        node_claim=NodeClaim(native, "Fictional live name"),
        telemetry=(TelemetryValue("voltage", 3.9, "V"),),
    )
    retained = replace(
        observation(NOW + timedelta(minutes=5)),
        packet_id=43,
        ingest_class="retained",
        node_claim=NodeClaim(native, "Fictional cached name"),
        telemetry=(TelemetryValue("voltage", 3.1, "V"), TelemetryValue("temperature", 280, "K")),
    )
    if retained_first:
        apply(database, repository, delivery("retained", retained))
        fallback = PostgresSourceRepository(database).node_data(node_id)
        assert fallback.latest_metadata_at is None
        assert "name_from_fallback_metadata" in fallback.notes
        assert all(row.received_at is None and row.age_unknown for row in fallback.telemetry)
    apply(database, repository, delivery("live", live))
    if not retained_first:
        apply(database, repository, delivery("retained", retained))
    data = PostgresSourceRepository(database).node_data(node_id)
    metrics = {row.name: row for row in data.telemetry}
    assert data.latest_metadata_at == NOW
    assert metrics["voltage"].value == 3.9 and metrics["voltage"].received_at == NOW
    assert metrics["voltage"].ingest_class == "live" and not metrics["voltage"].age_unknown
    assert metrics["temperature"].value == 280 and metrics["temperature"].received_at is None
    assert metrics["temperature"].ingest_class == "retained" and metrics["temperature"].age_unknown
    with database.session() as session:
        node = session.get(NodeProjection, node_id)
        assert node is not None and node.name == "Fictional live name"
    older_live = replace(
        live,
        received_at=NOW - timedelta(minutes=1),
        packet_id=44,
        node_claim=None,
        telemetry=(TelemetryValue("temperature", 285, "K"),),
    )
    apply(database, repository, delivery("older-live-missing-attribute", older_live))
    data = PostgresSourceRepository(database).node_data(node_id)
    assert data.latest_metadata_at == NOW
    assert next(row for row in data.telemetry if row.name == "temperature").value == 285
    assert "fallback_metadata_unverified" not in data.notes


def test_fallback_telemetry_keeps_plausible_reported_age_without_claiming_live_metadata(
    database: Database,
) -> None:
    repository = seed(database)
    claim_time = NOW - timedelta(days=30)
    data = replace(
        observation(),
        ingest_class="retained",
        reported_at=claim_time,
        reported_time_state="plausible",
        telemetry=(TelemetryValue("voltage", 3.1, "V"),),
    )
    apply(database, repository, delivery("cached-known-age", data))
    facts = PostgresSourceRepository(database).node_data(
        mesh_node_id("fictional-network", 0x12345678)
    )
    assert facts.latest_metadata_at is None
    assert facts.telemetry[0].received_at == claim_time
    assert facts.telemetry[0].ingest_class == "retained" and not facts.telemetry[0].age_unknown


def test_retained_map_report_after_live_position_cannot_move_or_refresh_node(
    database: Database,
) -> None:
    repository = seed(database)
    live = replace(observation(), position=PositionSample(10, 20, 32))
    apply(database, repository, delivery("live-fix", live))
    old_map = replace(
        observation(NOW + timedelta(minutes=5)),
        packet_id=43,
        is_map_report=True,
        ingest_class="retained",
        position=PositionSample(11, 21, 15, origin="map_report"),
    )
    apply(database, repository, delivery("retained-map-after-spool", old_map, delayed=True))
    positions = read(database).positions
    selection = select_position(positions, until=NOW + timedelta(hours=1))
    assert selection.effective is not None and selection.effective.longitude == 20
    assert selection.effective.observed_at == NOW
    cached = next(row for row in positions if row.origin == "map_report")
    assert cached.ingest_class == "retained" and cached.age_unknown
    with database.session() as session:
        row = session.scalar(
            select(IngestionReceiptRow).where(
                IngestionReceiptRow.receipt_id == "retained-map-after-spool"
            )
        )
        assert row is not None and row.ingest_class == "retained"


def test_neighbor_report_has_one_sample_across_sources_and_zero_claim_keeps_no_rf_edge(
    database: Database,
) -> None:
    repository = seed(database, second_source=True)
    data = replace(
        observation(),
        packet_type="neighborinfo",
        port=71,
        neighbors=NeighborReport(0x12345678, (NeighborEntry(9, 7.5), NeighborEntry(10, 0))),
    )
    apply(database, repository, delivery("first-path", data))
    apply(
        database,
        repository,
        delivery(
            "second-path",
            replace(data, received_at=NOW + timedelta(seconds=30)),
            source="second-source",
        ),
    )
    result = read(database)
    links = [row for row in result.links if row.evidence == "reported_neighbor"]
    assert len(links) == 1 and links[0].transmitter == mesh_node_id("fictional-network", 9)
    assert set(links[0].delivery_source_ids) == {"fictional-source", "second-source"}
    with database.session() as session:
        history = list(session.scalars(select(ObservationHistoryRow)))
        assert all(row.payload["neighbors"]["neighbors"][1]["snr_db"] == 0 for row in history)


def test_mqtt_downlink_unknown_hops_and_implicit_zero_never_create_local_rf_evidence(
    database: Database,
) -> None:
    repository = seed(database)
    data = observation()
    apply(database, repository, delivery("downlink", replace(data, via_mqtt=True)))
    apply(
        database,
        repository,
        delivery("unknown-hop", replace(data, packet_id=43, hop_start=0, hop_limit=0)),
    )
    apply(
        database,
        repository,
        delivery("zero", replace(data, packet_id=44, snr_db=0, rssi_dbm=None)),
    )
    result = read(database)
    assert len(result.links) == 1 and result.links[0].evidence == "gateway_reported_reception"
    assert result.links[0].snr_db is None
    assert all(row.evidence != "local_reception" for row in result.links)


def test_traceroute_unknown_relay_breaks_edges_and_absent_return_does_not_fabricate_path(
    database: Database,
) -> None:
    repository = seed(database)
    data = replace(
        observation(),
        packet_type="traceroute",
        port=70,
        native_destination=2,
        traceroute=RouteReport((3, 0xFFFFFFFF, 4), (5, None, 0, 7), (), (), 123),
    )
    apply(database, repository, delivery("route", data))
    links = [row for row in read(database).links if row.evidence == "traceroute"]
    assert {(row.transmitter, row.receiver) for row in links} == {
        (mesh_node_id("fictional-network", 2), mesh_node_id("fictional-network", 3)),
        (mesh_node_id("fictional-network", 4), mesh_node_id("fictional-network", 0x12345678)),
    }
    assert all(row.snr_db in {5, 7} for row in links)
    with database.session() as session:
        assert session.get(NodeProjection, mesh_node_id("fictional-network", 0xFFFFFFFF)) is None


@pytest.mark.parametrize(
    "state", ["decoded_by_gateway", "decrypted_by_hoptrellis", "decoding_failed"]
)
def test_known_or_failed_decoded_content_cannot_survive_as_ciphertext_in_db_or_work(
    database: Database, state: str
) -> None:
    repository = seed(database)
    canary = b"fictional-prohibited-message-body-canary"
    data = replace(
        observation(),
        decode_state=state,
        ciphertext=canary,
        reported_at=NOW,
        reported_time_state="plausible",
        payload_bytes=len(canary),
    )
    apply(database, repository, delivery("private-content", data))
    with database.session() as session:
        values = [row.payload for row in session.scalars(select(IngestionReceiptRow))]
        values.extend(row.payload for row in session.scalars(select(ObservationHistoryRow)))
        values.extend(row.payload for row in session.scalars(select(CommittedWork)))
        serialized = json.dumps(values)
        assert canary.decode() not in serialized and canary.hex() not in serialized
    decoded = decode_observation(encode_observation(data))
    assert decoded.ciphertext is None and decoded.reported_at == NOW


def test_opaque_ciphertext_is_retained_only_when_type_is_unknown(database: Database) -> None:
    repository = seed(database)
    data = replace(
        observation(),
        decode_state="encrypted_no_matching_key",
        ciphertext=b"fictional opaque",
        port=None,
        node_claim=NodeClaim(0x12345678, "must not derive"),
    )
    apply(database, repository, delivery("opaque", data))
    with database.session() as session:
        row = session.scalar(select(IngestionReceiptRow))
        assert row is not None
        decoded = decode_observation(row.admitted_payload)
        assert decoded.ciphertext == b"fictional opaque" and decoded.node_claim is None


def test_nonfinite_metadata_is_rejected_without_poisoning_following_receipt(
    database: Database,
) -> None:
    repository = seed(database)
    with pytest.raises(ValueError):
        repository.append(delivery("bad", replace(observation(), snr_db=float("nan"))))
    assert apply(database, repository, delivery("good", observation()))["status"] == "projected"


def test_identity_read_budget_drops_explicitly_and_next_key_still_projects(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    monkeypatch.setattr(ingestion, "MAX_IDENTITY_RECORDS", 2)
    for id in ("first", "second"):
        apply(database, repository, delivery(id, observation()))
    result = apply(database, repository, delivery("over-budget", observation()))
    assert result["status"] == "dropped" and result["reason"] == "identity_record_budget"
    assert (
        apply(database, repository, delivery("next-key", replace(observation(), packet_id=43)))[
            "status"
        ]
        == "projected"
    )
    with database.session() as session:
        dropped = session.scalar(
            select(IngestionReceiptRow).where(IngestionReceiptRow.receipt_id == "over-budget")
        )
        assert (
            dropped is not None
            and dropped.projected_at is not None
            and dropped.drop_reason == "identity_record_budget"
        )


def test_workspace_read_budget_fails_instead_of_returning_partial_totals(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    for id in ("first", "second"):
        apply(database, repository, delivery(id, observation()))
    monkeypatch.setattr(ingestion, "MAX_QUERY_RECORDS", 1)
    with pytest.raises(WorkspaceQueryTooLarge):
        read(database)


def test_ten_minute_boundary_is_anchored_and_24_hour_replay_reach_is_bounded(
    database: Database,
) -> None:
    repository = seed(database)
    for id, delta in [
        ("anchor", timedelta()),
        ("at-window-end", timedelta(minutes=10)),
        ("after-window", timedelta(minutes=10, microseconds=1)),
        ("at-replay-end", timedelta(hours=24)),
        ("after-replay", timedelta(hours=24, microseconds=1)),
    ]:
        apply(database, repository, delivery(id, replace(observation(), received_at=NOW + delta)))
    result = read(database)
    chronological = sorted(result.receptions, key=lambda row: row.received_at)
    assert [row.counts_as_traffic for row in chronological] == [True, True, False, False, True]
    assert len(result.packets) == 2


def test_incomparable_digest_kinds_outside_window_do_not_claim_reuse_or_replay(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("decoded", observation()))
    opaque = replace(
        observation(NOW + timedelta(minutes=11)),
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
        port=None,
        decode_state="encrypted_no_matching_key",
    )
    apply(database, repository, delivery("opaque", opaque))
    result = read(database)
    assert len(result.packets) == 2
    assert all("packet_id_reused" not in packet.provenance for packet in result.packets)
    assert all(row.counts_as_traffic for row in result.receptions)


def test_retained_positions_keep_claimed_age_unknown_age_and_normal_precedence(
    database: Database,
) -> None:
    repository = seed(database)
    stale_fix = NOW - timedelta(days=1)
    retained = replace(
        observation(),
        ingest_class="retained",
        position=PositionSample(10, 20, 32, fix_time=stale_fix),
    )
    apply(database, repository, delivery("retained-known-age", retained))
    first = read(database).positions[0]
    assert first.observed_at == stale_fix and first.received_at == NOW
    assert first.ingest_class == "retained" and not first.age_unknown
    absent = replace(
        retained,
        packet_id=43,
        received_at=NOW + timedelta(minutes=1),
        position=PositionSample(11, 21, 32),
    )
    apply(database, repository, delivery("retained-unknown-age", absent))
    live = replace(
        observation(NOW - timedelta(hours=1)), packet_id=44, position=PositionSample(12, 22, 32)
    )
    apply(database, repository, delivery("older-live", live))
    positions = read(database).positions
    result = select_position(positions, until=NOW + timedelta(hours=1))
    assert result.effective is not None and result.effective.longitude == 22
    assert any(position.age_unknown for position in result.history)
    assert len(result.history) == 3


def test_possible_replay_position_keeps_history_without_refreshing_effective_fix(
    database: Database,
) -> None:
    repository = seed(database)
    first = replace(observation(), position=PositionSample(10, 20, 32))
    apply(database, repository, delivery("first", first))
    later = replace(first, received_at=NOW + timedelta(hours=1))
    apply(database, repository, delivery("replayed", later))
    positions = read(database).positions
    result = select_position(positions, until=NOW + timedelta(hours=2))
    assert result.effective is not None and result.effective.observed_at == NOW
    assert len(result.history) == 2 and any(
        position.ingest_class == "possible_replay" for position in positions
    )


def test_partial_traceroute_return_never_invents_last_hop_to_initiator(database: Database) -> None:
    repository = seed(database)
    data = replace(
        observation(),
        packet_type="traceroute",
        port=70,
        native_destination=2,
        traceroute=RouteReport((3,), (5, 7), (4, 5), (), 123),
    )
    apply(database, repository, delivery("partial-route", data))
    links = [row for row in read(database).links if row.evidence == "traceroute"]
    pairs = {(row.transmitter, row.receiver) for row in links}
    assert (mesh_node_id("fictional-network", 5), mesh_node_id("fictional-network", 2)) not in pairs
    assert (mesh_node_id("fictional-network", 4), mesh_node_id("fictional-network", 5)) in pairs


@pytest.mark.parametrize("late_first", [False, True])
def test_traceroute_uses_most_complete_copy_per_direction_once_across_sources(
    database: Database, late_first: bool
) -> None:
    repository = seed(database, second_source=True)
    first = replace(
        observation(),
        packet_type="traceroute",
        port=70,
        native_destination=2,
        traceroute=RouteReport((3, 4), (5, 6, 7), (5,), (), 123),
    )
    complete = replace(
        first,
        received_at=NOW + timedelta(seconds=30),
        traceroute=RouteReport((3,), (8, 9), (5, 6), (1, 2, 3), 123),
    )
    records = [
        delivery("first-copy", first),
        delivery("complete-copy", complete, source="second-source"),
    ]
    for item in reversed(records) if late_first else records:
        apply(database, repository, item)
    apply(
        database,
        repository,
        delivery("repeat-copy", replace(complete, received_at=NOW + timedelta(seconds=40))),
    )
    views = PostgresObservationRepository(database)

    def node(value: int) -> str:
        return mesh_node_id("fictional-network", value)

    forward = {(node(2), node(3)), (node(3), node(4)), (node(4), node(0x12345678))}
    reverse = {(node(0x12345678), node(5)), (node(5), node(6)), (node(6), node(2))}
    # The first source also delivered the repeat of the complete return. The second
    # source delivered only the selected return, so the forward evidence stays absent.
    for source, expected in (("fictional-source", forward | reverse), ("second-source", reverse)):
        result = views.read_workspace(
            WorkspaceQuery(WorkspaceFilters(source=source, evidence="traceroute"), QUERY.range)
        )
        assert result.statistics.link_samples == len(expected)
        assert len(result.links) == len(expected) and all(
            row.sample_count == 1 for row in result.links
        )
        edges = {(row.transmitter, row.receiver): row for row in result.links}
        assert set(edges) == expected
        if forward <= expected:
            assert edges[node(2), node(3)].snr_db == 5
            assert edges[node(2), node(3)].observed_at == NOW
        assert edges[node(5), node(6)].snr_db == 2
        assert edges[node(5), node(6)].observed_at == complete.received_at


def test_traceroute_copy_inside_window_survives_first_copy_before_window(
    database: Database,
) -> None:
    repository = seed(database, second_source=True)
    first = replace(
        observation(NOW - timedelta(minutes=1)),
        packet_type="traceroute",
        port=70,
        native_destination=2,
        traceroute=RouteReport((3,), (5, 7), (4,), (), 123),
    )
    apply(database, repository, delivery("before-window", first))
    query = WorkspaceQuery(range=TimeRange(NOW, NOW + timedelta(minutes=1)))
    richer = replace(
        first,
        received_at=NOW,
        traceroute=RouteReport((3,), (5, 7), (4, 5), (1, 2, 3), 123),
    )
    apply(database, repository, delivery("inside-window", richer, source="second-source"))
    with database.session() as session:
        links = [
            row for row in read_ingestion(session, query).links if row.evidence == "traceroute"
        ]
    assert len(links) == 5
    assert all(row.observed_at == NOW for row in links)
    assert all(row.delivery_source_ids == ("second-source",) for row in links)
    assert any(
        row.transmitter == mesh_node_id("fictional-network", 5)
        and row.receiver == mesh_node_id("fictional-network", 2)
        for row in links
    )


def test_incompatible_traceroute_copies_never_splice_invented_hops(database: Database) -> None:
    repository = seed(database)
    first = replace(
        observation(),
        packet_type="traceroute",
        port=70,
        native_destination=2,
        traceroute=RouteReport((3,), (5, 7), (4,), (), 123),
    )
    apply(database, repository, delivery("first", first))
    incompatible = replace(
        first,
        received_at=NOW + timedelta(seconds=10),
        traceroute=RouteReport((8, 9), (1, 2, 3), (10, 11), (4, 5, 6), 123),
    )
    apply(database, repository, delivery("different-path", incompatible))
    mismatched_request = replace(
        first,
        received_at=NOW + timedelta(seconds=20),
        traceroute=RouteReport((3, 12), (1, 2, 3), (4, 13), (4, 5, 6), 999),
    )
    apply(database, repository, delivery("different-request", mismatched_request))
    links = [row for row in read(database).links if row.evidence == "traceroute"]
    assert len(links) == 3
    allowed = {mesh_node_id("fictional-network", native) for native in (2, 3, 4, 0x12345678)}
    assert all(row.transmitter in allowed and row.receiver in allowed for row in links)


def test_daily_history_has_composite_primary_key_no_foreign_keys_or_default_partition(
    database: Database,
) -> None:
    seed(database)
    with database.session() as session:
        primary = session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid='observation_history'::regclass AND contype='p'"
            )
        ).scalar_one()
        assert "received_at, receipt_id" in primary
        assert (
            session.execute(
                text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conrelid='observation_history'::regclass AND contype='f'"
                )
            ).scalar_one()
            == 0
        )
        bounds = (
            session.execute(
                text(
                    "SELECT pg_get_expr(c.relpartbound,c.oid) FROM pg_inherits i "
                    "JOIN pg_class c ON c.oid=i.inhrelid "
                    "WHERE i.inhparent='observation_history'::regclass"
                )
            )
            .scalars()
            .all()
        )
        # Today and the seven days ahead.
        assert len(bounds) == 8 and "DEFAULT" not in bounds


def test_late_anchor_rebuilds_metadata_age_when_a_previously_counted_copy_becomes_replay(
    database: Database,
) -> None:
    repository = seed(database)
    midnight = NOW.replace(hour=0)
    decoded = replace(
        observation(midnight + timedelta(minutes=3)),
        packet_type="nodeinfo",
        port=4,
        node_claim=NodeClaim(0x12345678, "Fictional latest name"),
        telemetry=(TelemetryValue("voltage", 3.3, "V"),),
    )
    apply(database, repository, delivery("B", decoded))
    apply(
        database,
        repository,
        delivery("C", replace(decoded, received_at=midnight + timedelta(minutes=6))),
    )
    retained = replace(
        decoded,
        received_at=midnight + timedelta(minutes=7),
        packet_id=43,
        ingest_class="retained",
        node_claim=NodeClaim(0x12345678, "Fictional obsolete retained name"),
        telemetry=(TelemetryValue("voltage", 1.2, "V"),),
    )
    apply(database, repository, delivery("retained-after-live", retained))
    late = replace(
        observation(midnight - timedelta(minutes=5)),
        port=None,
        packet_type="encrypted",
        decode_state="encrypted_no_matching_key",
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
    )
    result = apply(database, repository, delivery("A", late, delayed=True))
    assert result["metadata_complete"]
    with database.session() as session:
        identity = session.get(NodeIdentityRow, mesh_node_id("fictional-network", 0x12345678))
        assert identity is not None and identity.metadata_at == decoded.received_at
        assert identity.metrics[0]["received_at"] == decoded.received_at.isoformat()
        assert identity.metrics[0]["value"] == 3.3
        node = session.get(NodeProjection, identity.id)
        assert node is not None and node.name == "Fictional latest name"
