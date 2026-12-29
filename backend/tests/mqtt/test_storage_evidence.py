"""PostgreSQL acceptance for honest packet identity, evidence labels, and samples."""

import math
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any, get_args

import pytest
from bunnyui.domain.ingestion import (
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    TelemetryValue,
)
from bunnyui.domain.observations import IdempotencyConflict
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import (
    EvidenceType,
    TimeRange,
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
)
from bunnyui.storage.models import CommittedWork, NodeProjection, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.tests.mqtt.test_ingestion import NOW, QUERY, apply, delivery, observation, read, seed

pytestmark = pytest.mark.integration
EVIDENCE: tuple[EvidenceType, ...] = get_args(EvidenceType)
NETWORK = "fictional-network"
SENDER, GATEWAY, OTHER_GATEWAY = 0x12345678, 0x87654321, 0x11111111


def workspace(database: Database, query: WorkspaceQuery = QUERY) -> Workspace:
    return PostgresObservationRepository(database).read_workspace(query)


def filtered(database: Database, evidence: EvidenceType) -> Workspace:
    return workspace(database, replace(QUERY, filters=WorkspaceFilters(evidence=evidence)))


def opaque(at: datetime) -> MeshObservation:
    return replace(
        observation(at),
        decode_state="encrypted_no_matching_key",
        packet_type="encrypted",
        port=None,
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
    )


def packet_ids(database: Database) -> dict[datetime, str]:
    return {row.received_at: row.packet for row in read(database).receptions}


# Packet identity


@pytest.mark.parametrize("order", list(permutations("ABR")))
def test_late_anchor_split_never_reuses_an_identity_in_any_project_order(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    times = {
        "A": NOW + timedelta(minutes=8),
        "B": NOW + timedelta(minutes=5),
        "R": NOW - timedelta(minutes=4),
    }
    items = {
        "A": opaque(times["A"]),
        "B": observation(times["B"]),
        "R": observation(times["R"]),
    }
    for name in order:
        apply(database, repository, delivery(name, items[name], delayed=True))
    ids = packet_ids(database)
    # B is inside R's anchored window. A is outside it, although A was inside B's.
    assert ids[times["R"]] == ids[times["B"]] != ids[times["A"]]
    with database.session() as session:
        stored = set(session.scalars(select(LogicalPacketRow.id)))
        keys = {row.id: row.first_received_at for row in session.scalars(select(PacketKeyRow))}
    assert stored == set(ids.values())
    assert keys == {ids[times["R"]]: times["R"], ids[times["A"]]: times["A"]}
    statistics = workspace(database).statistics
    assert (statistics.logical_packets, statistics.receptions) == (2, 3)
    another = opaque(NOW + timedelta(minutes=9))
    apply(database, repository, delivery("D", another, delayed=True))
    assert packet_ids(database) == ids | {another.received_at: ids[times["A"]]}


@pytest.mark.parametrize("order", list(permutations("ECR")))
def test_excluded_copy_split_from_a_moved_anchor_keeps_its_own_identity(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    times = {
        "E": NOW + timedelta(minutes=8),
        "C": NOW + timedelta(minutes=5),
        "R": NOW - timedelta(minutes=4),
    }
    items = {
        "E": replace(observation(times["E"]), ingest_class="retained", fingerprint="c" * 64),
        "C": observation(times["C"]),
        "R": observation(times["R"]),
    }
    for name in order:
        apply(database, repository, delivery(name, items[name], delayed=True))
    ids = packet_ids(database)
    assert ids[times["R"]] == ids[times["C"]] != ids[times["E"]]
    statistics = workspace(database).statistics
    assert (statistics.logical_packets, statistics.receptions) == (1, 2)
    assert statistics.excluded_observations == 1
    with database.session() as session:
        assert set(session.scalars(select(LogicalPacketRow.id))) == set(ids.values())
        assert set(session.scalars(select(PacketKeyRow.id))) == {ids[times["R"]]}


# Idempotent admission


@pytest.mark.parametrize("value", [1.0000000200408773e20, 3.399999952144364e38])
def test_large_float_retry_is_a_duplicate_and_one_changed_bit_is_a_conflict(
    database: Database, value: float
) -> None:
    repository = seed(database)

    def reading(number: float) -> MeshObservation:
        return replace(
            observation(), snr_db=number, telemetry=(TelemetryValue("voltage", number, "V"),)
        )

    item = delivery("large-float", reading(value))
    first = repository.append(item)
    with database.session() as session:
        row = session.get(IngestionReceiptRow, first.work_id)
        # JSONB returns another number form. Without that, this test proves nothing.
        assert row is not None and row.admitted_payload["snr_db"] != value
    retry = repository.append(item)
    assert retry.duplicate and retry.work_id == first.work_id
    changed = math.nextafter(value, 0.0)
    for data in (
        reading(changed),
        replace(item.observation, telemetry=(TelemetryValue("voltage", changed, "V"),)),
        replace(item.observation, telemetry=()),
    ):
        with pytest.raises(IdempotencyConflict):
            repository.append(replace(item, observation=data))
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 1
        assert session.scalar(select(func.count()).select_from(CommittedWork)) == 1


# Evidence labels


@pytest.mark.parametrize(
    "ingest_class,connection,hops",
    [
        ("device_cache", "tcp", 0),
        ("device_cache", "tcp", 3),
        ("retained", "mqtt", 3),
        ("backlog", "mqtt", 3),
        ("import", "mqtt", 3),
    ],
)
def test_excluded_observation_is_never_rf_evidence(
    database: Database, ingest_class: str, connection: str, hops: int
) -> None:
    repository = seed(database)
    data = replace(
        observation(),
        ingest_class=ingest_class,
        connection=connection,
        hop_start=hops,
        hop_limit=hops,
    )
    apply(database, repository, delivery("excluded", data))
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (0, 0)
    assert result.statistics.excluded_observations == 1 and result.links == ()
    copy = result.traffic[0].receptions[0]
    assert copy.evidence == copy.ingest_class == ingest_class
    assert copy.evidence not in EVIDENCE and not copy.counts_as_traffic
    for evidence in EVIDENCE:
        selected = filtered(database, evidence)
        assert selected.nodes == selected.traffic == selected.links == ()
        assert selected.statistics.excluded_observations == 0


def test_possible_replay_is_labeled_and_absent_from_reception_evidence(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("first", observation()))
    apply(database, repository, delivery("replay", observation(NOW + timedelta(hours=1))))
    result = workspace(database)
    assert (result.statistics.receptions, result.statistics.excluded_observations) == (1, 1)
    assert {(row.counts_as_traffic, row.evidence) for row in result.traffic[0].receptions} == {
        (True, "gateway_reported_reception"),
        (False, "possible_replay"),
    }
    selected = filtered(database, "gateway_reported_reception")
    assert selected.statistics.logical_packets == selected.statistics.receptions == 1
    assert selected.statistics.excluded_observations == 0
    assert selected.traffic[0].observation_count == 1


def test_gateway_uplink_counts_as_observed_traffic_without_a_reception(
    database: Database,
) -> None:
    repository = seed(database)
    uplink = replace(observation(), gateway_id=SENDER)
    apply(database, repository, delivery("uplink", uplink))
    result = workspace(database)
    assert result.statistics.logical_packets == result.statistics.receptions == 1
    assert result.traffic[0].receptions[0].evidence == "gateway_uplink"
    assert result.links == ()
    for evidence in EVIDENCE:
        assert filtered(database, evidence).traffic == ()
    heard = replace(observation(NOW + timedelta(seconds=1)), gateway_id=GATEWAY)
    apply(database, repository, delivery("heard", heard))
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 2)
    assert [(row.receiver, row.sample_count) for row in result.links] == [
        (mesh_node_id(NETWORK, GATEWAY), 1)
    ]
    selected = filtered(database, "gateway_reported_reception")
    assert (selected.statistics.logical_packets, selected.statistics.receptions) == (1, 1)


# Independent signal samples


def test_unchanged_neighbor_report_refreshes_the_link_without_another_sample(
    database: Database,
) -> None:
    repository = seed(database)
    report = replace(
        observation(NOW - timedelta(hours=6)),
        packet_type="neighborinfo",
        port=71,
        neighbors=NeighborReport(SENDER, (NeighborEntry(9, 7.5),), interval_seconds=14400),
    )
    apply(database, repository, delivery("earlier", report))
    apply(database, repository, delivery("later", replace(report, received_at=NOW, packet_id=43)))

    def selected(until: datetime) -> Workspace:
        return workspace(
            database,
            WorkspaceQuery(
                WorkspaceFilters(evidence="reported_neighbor"),
                TimeRange(NOW - timedelta(days=1), until),
            ),
        )

    result = selected(NOW + timedelta(hours=9))
    assert len(result.links) == 1 and result.statistics.link_samples == 1
    link = result.links[0]
    assert (link.sample_count, link.known_signal_samples, link.snr_db) == (1, 1, 7.5)
    assert link.possibly_cached_repeats == 1 and link.observed_at == NOW
    assert link.freshness == "fresh" and link.freshness_seconds == 2 * 14400 + 3600
    assert selected(NOW + timedelta(hours=9, seconds=1)).links[0].freshness == "stale"
    # Both reports stay in history, and both packets still count.
    assert workspace(database).statistics.logical_packets == 2
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 2


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_deliveries_sample_each_gateway_once_per_packet(
    database: Database, reverse: bool
) -> None:
    repository = seed(database, second_source=True)
    first = observation()
    items = [
        delivery("first", first),
        delivery("redelivered", replace(first, received_at=NOW + timedelta(seconds=1))),
        delivery(
            "overlap",
            replace(first, received_at=NOW + timedelta(seconds=2)),
            source="second-source",
        ),
        delivery(
            "other-gateway",
            replace(
                first,
                received_at=NOW + timedelta(seconds=3),
                gateway_id=OTHER_GATEWAY,
                snr_db=2.5,
            ),
            source="second-source",
        ),
        delivery(
            "next-packet",
            replace(first, received_at=NOW + timedelta(minutes=1), packet_id=43, snr_db=1.5),
        ),
    ]
    for item in reversed(items) if reverse else items:
        apply(database, repository, item)
    result = workspace(database)
    statistics = result.statistics
    assert (statistics.logical_packets, statistics.receptions) == (2, 5)
    assert statistics.link_samples == 3
    links = {row.receiver: row for row in result.links}
    shared = links[mesh_node_id(NETWORK, GATEWAY)]
    other = links[mesh_node_id(NETWORK, OTHER_GATEWAY)]
    assert len(result.links) == 2
    # Three copies of one packet must not outweigh the next packet: (7.5 + 1.5) / 2.
    assert (shared.sample_count, shared.snr_db) == (2, 4.5)
    assert (other.sample_count, other.snr_db) == (1, 2.5)
    record = next(row for row in read(database).links if row.observed_at == NOW)
    assert record.source_id == "fictional-source"
    assert record.delivery_pairs == (("fictional-source", "mqtt"), ("second-source", "mqtt"))
    for source, expected, samples in (
        ("fictional-source", {shared.id}, 2),
        ("second-source", {shared.id, other.id}, 1),
    ):
        selected = workspace(database, replace(QUERY, filters=WorkspaceFilters(source=source)))
        assert {row.id for row in selected.links} == expected
        assert next(row for row in selected.links if row.id == shared.id).sample_count == samples


def test_local_measurement_and_mqtt_claim_of_one_reception_keep_separate_evidence(
    database: Database,
) -> None:
    repository = seed(database, second_source=True)
    local = replace(observation(), connection="tcp", decode_state="decoded_by_radio")
    apply(database, repository, delivery("local", local))
    claim = observation(NOW + timedelta(seconds=1))
    apply(database, repository, delivery("claim", claim, source="second-source"))
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 2)
    assert {(row.evidence, row.source_id, row.sample_count) for row in result.links} == {
        ("local_reception", "fictional-source", 1),
        ("gateway_reported_reception", "second-source", 1),
    }


# Node metadata


def facts(
    session: Session, native: int
) -> tuple[str, datetime | None, datetime | None, list[dict[str, Any]], list[str]]:
    id = mesh_node_id(NETWORK, native)
    node, identity = session.get(NodeProjection, id), session.get(NodeIdentityRow, id)
    assert node is not None and identity is not None
    return node.name, identity.name_at, identity.metadata_at, identity.metrics, identity.notes


def named(native: int, name: str, at: datetime, packet_id: int) -> MeshObservation:
    return replace(
        observation(at),
        native_sender=native,
        packet_id=packet_id,
        packet_type="nodeinfo",
        port=4,
        node_claim=NodeClaim(native, name),
    )


def measured(native: int, at: datetime, packet_id: int) -> MeshObservation:
    return replace(
        observation(at),
        native_sender=native,
        packet_id=packet_id,
        packet_type="telemetry",
        port=67,
        telemetry=(TelemetryValue("voltage", 3.9, "V"),),
    )


def test_newer_telemetry_never_masks_the_latest_name_in_any_order(database: Database) -> None:
    repository = seed(database)
    renamed_at, measured_at = NOW - timedelta(minutes=100), NOW - timedelta(minutes=90)
    for index, order in enumerate(permutations(("ancient", "old", "new", "telemetry"))):
        native = 0x20000000 + index
        items = {
            "ancient": named(native, "Ancient", NOW - timedelta(hours=4), 50),
            "old": named(native, "Old", NOW - timedelta(hours=3), 51),
            "new": named(native, "New", renamed_at, 52),
            "telemetry": measured(native, measured_at, 53),
        }
        for name in order:
            apply(database, repository, delivery(f"{index}-{name}", items[name], delayed=True))
        with database.session() as session:
            incremental = facts(session, native)
            assert incremental[:3] == ("New", renamed_at, measured_at), order
            assert ingestion._rebuild_metadata(  # pyright: ignore[reportPrivateUsage]
                session, NETWORK, native
            )
            assert facts(session, native) == incremental, order


def test_late_anchor_rebuild_keeps_the_name_claim_time(database: Database) -> None:
    repository = seed(database)
    renamed_at = NOW - timedelta(hours=1)
    counted = measured(SENDER, NOW + timedelta(minutes=3), 60)
    copy = replace(counted, received_at=NOW + timedelta(minutes=6))
    apply(database, repository, delivery("name", named(SENDER, "New", renamed_at, 50)))
    apply(database, repository, delivery("counted", counted))
    apply(database, repository, delivery("copy", copy))
    with database.session() as session:
        assert facts(session, SENDER)[:3] == ("New", renamed_at, copy.received_at)
    anchor = replace(opaque(NOW - timedelta(minutes=5)), packet_id=60)
    apply(database, repository, delivery("late-anchor", anchor, delayed=True))
    # The copy became a possible replay, so the metadata time returned to the first one.
    with database.session() as session:
        assert facts(session, SENDER)[:3] == ("New", renamed_at, counted.received_at)
    older = named(SENDER, "Old", NOW - timedelta(hours=2), 51)
    apply(database, repository, delivery("older-name", older, delayed=True))
    with database.session() as session:
        assert facts(session, SENDER)[:3] == ("New", renamed_at, counted.received_at)


def test_copy_that_stops_being_a_replay_regains_its_claim_in_any_order(
    database: Database,
) -> None:
    repository = seed(database)
    last = NOW + timedelta(minutes=15)
    for index, order in enumerate(permutations("ACN")):
        native = 0x30000000 + index
        first = named(native, "First", NOW, 42)
        items = {
            "A": first,
            # C repeats A outside A's window, but it is inside the window that N opens.
            "C": replace(first, received_at=last),
            "N": replace(
                named(native, "Second", NOW + timedelta(minutes=11), 42), fingerprint="c" * 64
            ),
        }
        for name in order:
            apply(database, repository, delivery(f"{index}-{name}", items[name], delayed=True))
        with database.session() as session:
            incremental = facts(session, native)
            assert incremental[:3] == ("First", last, last), order
            assert ingestion._rebuild_metadata(  # pyright: ignore[reportPrivateUsage]
                session, NETWORK, native
            )
            assert facts(session, native) == incremental, order


def test_source_first_seen_through_an_observation_advertises_a_capability(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("before-source-change", observation()))
    with database.session() as session:
        source = session.get(SourceProjection, "fictional-source")
        assert source is not None and source.capabilities == ["observe"]
