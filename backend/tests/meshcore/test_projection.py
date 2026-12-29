"""PostgreSQL acceptance for MeshCore packet identity, evidence, and node metadata."""

import asyncio
import base64
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
from typing import Any
from uuid import UUID, uuid4

import pytest
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    PositionSample,
    PublicKeyClaim,
    TelemetryValue,
)
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSourceType
from bunnyui.domain.observations import IdempotencyConflict, utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.domain.workspace import (
    ReplayBatch,
    TimeRange,
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.identity_tables import IdentityTrustRow
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
)
from bunnyui.storage.ingestion import (
    PostgresIngestionRepository,
    ensure_ingestion_partitions,
    project_observation,
    read_ingestion,
)
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.models import CommittedWork, NodeProjection, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshcore.codec import decode_packet
from sqlalchemy import event, func, select, text

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
QUERY = WorkspaceQuery(range=TimeRange(NOW - timedelta(days=2), NOW + timedelta(days=2)))
NETWORK, OTHER_NETWORK, MESHTASTIC = "fictional-meshcore", "other-meshcore", "fictional-meshtastic"
COMPANION, REPEATER, STATUS = "fictional-companion", "fictional-repeater", "fictional-status"
OTHER_COMPANION, RADIO = "other-companion", "fictional-radio"
SENDER, DESTINATION, STRANGER = "a1" * 32, "b2" * 32, "d4" * 32
COMPANION_KEY, REPEATER_KEY = "c3" * 32, "e5" * 32
KEYED = "decoded_payload.hmac-sha256.v1:"
# Source ID, network, kind, and MeshCore source type.
SOURCES: tuple[tuple[str, str, str, MeshCoreSourceType | None], ...] = (
    (COMPANION, NETWORK, "meshcore", "companion"),
    (REPEATER, NETWORK, "meshcore", "repeater_log"),
    (STATUS, NETWORK, "meshcore", "repeater_status"),
    (OTHER_COMPANION, OTHER_NETWORK, "meshcore", "companion"),
    (RADIO, MESHTASTIC, "direct", None),
)


def heard(at: datetime = NOW) -> MeshObservation:
    """A zero-hop flood that a companion attributes to one full key."""
    return MeshObservation(
        received_at=at,
        native_sender=None,
        native_destination=None,
        packet_id=0,
        gateway_id=None,
        channel=None,
        packet_type="text_message",
        port=2,
        decode_state="decoded_by_radio",
        authenticity="unverified",
        ingest_class="live",
        via_mqtt=False,
        hop_start=0,
        hop_limit=0,
        rssi_dbm=-90.0,
        snr_db=7.5,
        fingerprint="a" * 64,
        fingerprint_kind=KEYED + "fictional",
        connection="tcp",
        protocol="meshcore",
        sender_key=SENDER,
        gateway_key=COMPANION_KEY,
        route_type=1,
    )


def logged(at: datetime = NOW) -> MeshObservation:
    """The same content in a repeater log, without a signal or a resolved sender."""
    return replace(
        heard(at),
        rssi_dbm=None,
        snr_db=None,
        sender_key=None,
        gateway_key=REPEATER_KEY,
        connection="serial",
    )


def advert(at: datetime, name: str, digest: str) -> MeshObservation:
    """Normalized adapter output for an advert whose signature established its sender."""
    return replace(
        heard(at),
        packet_type="advert",
        port=4,
        authenticity="public_key_verified",
        fingerprint=digest * 64,
        key_claim=PublicKeyClaim(SENDER, name),
        notes=("advert_signature_verified",),
    )


def contact(at: datetime, name: str) -> MeshObservation:
    """A contact record that the connected radio reports without authentication."""
    return replace(
        advert(at, name, "c"),
        packet_type="contact",
        port=None,
        authenticity="plaintext",
        ingest_class="device_cache",
        rssi_dbm=None,
        snr_db=None,
        route_type=None,
        notes=("radio_contact_record", "source_attribution_unverified"),
    )


def seed(database: Database) -> PostgresIngestionRepository:
    with database.session() as session:
        for id in (NETWORK, OTHER_NETWORK, MESHTASTIC):
            protocol = "meshtastic" if id == MESHTASTIC else "meshcore"
            session.add(NetworkRow(id=id, name=id, protocol=protocol))
        session.flush()
        for id, network, kind, source_type in SOURCES:
            settings: dict[str, Any] = {"name": f"Name of {id}", "enabled": True}
            if source_type is not None:
                settings = asdict(
                    MeshCoreSettings(
                        name=f"Name of {id}",
                        network_id=network,
                        source_type=source_type,
                        transport="serial",
                        endpoint=f"/dev/{id}",
                        expected_public_key=(
                            COMPANION_KEY if source_type == "companion" else REPEATER_KEY
                        ),
                        enabled=True,
                    )
                )
            session.add(
                SourceConfigurationRow(
                    id=id,
                    kind=kind,
                    network_id=network,
                    revision=1,
                    generation=7,
                    client_id=f"client-{id}",
                    settings=settings,
                )
            )
            session.add(
                SourceGenerationRow(
                    source_id=id,
                    generation=7,
                    network_id=network,
                    revision=1,
                    started_at=NOW - timedelta(days=2),
                )
            )
    return PostgresIngestionRepository(database)


def delivery(
    id: str, data: MeshObservation, source: str = COMPANION, network: str = NETWORK
) -> IngestionDelivery:
    return IngestionDelivery(source, 7, 7, network, id, data)


def apply(
    database: Database, repository: PostgresIngestionRepository, item: IngestionDelivery
) -> dict[str, str | bool | int]:
    receipt = repository.append(item)
    with database.session() as session:
        work = session.get(CommittedWork, UUID(receipt.work_id))
        assert work is not None
        ensure_ingestion_partitions(session, (item.observation.received_at.date(),))
        result = project_observation(session, work.payload)
        work.processed_at = utc_now()
        return result


def read(database: Database) -> ReplayBatch:
    with database.session("REPEATABLE READ") as session:
        return read_ingestion(session, QUERY)


def workspace(database: Database, filters: WorkspaceFilters | None = None) -> Workspace:
    query = replace(QUERY, filters=filters or WorkspaceFilters())
    return PostgresObservationRepository(database).read_workspace(query)


def node(key: str, network: str = NETWORK) -> str:
    return meshcore_node_id(network, key)


def stored_nodes(database: Database) -> set[str]:
    with database.session() as session:
        return set(session.scalars(select(NodeProjection.id)))


# Packet identity


def test_two_observers_share_one_packet_and_keep_their_own_receptions(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("companion", heard()))
    relayed = replace(
        logged(NOW + timedelta(seconds=5)),
        path_refs=("0b0c", "0d0e"),
        destination_key=DESTINATION,
    )
    apply(database, repository, delivery("repeater", relayed, REPEATER))
    result = read(database)
    assert len(result.packets) == 1 and len(result.receptions) == 2
    packet = result.packets[0]
    assert (packet.protocol, packet.packet_id) == ("meshcore", None)
    assert (packet.sender, packet.destination) == (node(SENDER), node(DESTINATION))
    assert "path_references_unresolved" in packet.provenance
    by_source = {row.source_id: row for row in result.receptions}
    local, repeater = by_source[COMPANION], by_source[REPEATER]
    assert (local.receiver, local.snr_db, local.rssi_dbm) == (node(COMPANION_KEY), 7.5, -90.0)
    # A log line reports no signal, and nothing nearby may supply one.
    assert (repeater.receiver, repeater.snr_db, repeater.rssi_dbm) == (
        node(REPEATER_KEY),
        None,
        None,
    )
    assert (local.evidence, repeater.evidence) == ("local_reception", "relayed_reception")
    assert [(row.transmitter, row.receiver) for row in result.links] == [
        (node(SENDER), node(COMPANION_KEY))
    ]
    with database.session() as session:
        history = list(
            session.scalars(
                select(ObservationHistoryRow).order_by(ObservationHistoryRow.received_at)
            )
        )
        assert [row.native_key for row in history] == [SENDER, None]
        assert history[1].payload["path_refs"] == ["0b0c", "0d0e"]
        assert all(
            (row.protocol, row.native_sender, row.packet_id) == ("meshcore", None, 0)
            for row in history
        )
        # Short references name no node, and no integer identity is derived from a key.
        identities = list(session.scalars(select(NodeIdentityRow)))
        keys = {row.native_key for row in identities}
        assert keys == {SENDER, DESTINATION, COMPANION_KEY, REPEATER_KEY}
        assert all(row.native_id is None and row.protocol == "meshcore" for row in identities)
        assert all(row.identity_state == "unverified" for row in identities)
        assert session.scalar(select(func.count()).select_from(PacketKeyRow)) == 0


def test_decoded_path_note_is_stored_once_beside_every_other_note(database: Database) -> None:
    repository = seed(database)
    # A flooded group message whose path holds two one-byte references.
    result = asyncio.run(
        decode_packet(
            b"\x15\x02\xaa\xbb\x11body",
            NOW,
            gateway_key=COMPANION_KEY,
            connection="tcp",
            extra_notes=("fictional_note", "fictional_note"),
        )
    )
    decoded = result.observation
    assert decoded is not None and decoded.path_refs == ("aa", "bb")
    assert decoded.notes.count("path_references_unresolved") == 1
    item = delivery("decoded", decoded)
    apply(database, repository, item)
    # The projector still supplies the note for an adapter that omits it.
    silent = replace(logged(), path_refs=("0b0c",))
    apply(database, repository, delivery("silent", silent, REPEATER))
    with database.session() as session:
        rows = session.scalars(select(ObservationHistoryRow)).all()
        by_source = {row.source_id: row for row in rows}
        assert by_source[COMPANION].notes == [
            "fictional_note",
            "sender_unresolved",
            "signal_not_reported",
            "path_references_unresolved",
            "payload_not_decrypted",
        ]
        assert by_source[REPEATER].notes == ["path_references_unresolved"]
        # The receipt keeps the adapter's exact report, which identifies a retry.
        receipt = session.get(IngestionReceiptRow, by_source[COMPANION].receipt_id)
        assert receipt is not None and receipt.admitted_payload["notes"] == list(decoded.notes)
    assert repository.append(item).duplicate


def expected_groups(offsets: tuple[int, ...]) -> list[set[int]]:
    groups: list[set[int]] = []
    for offset in sorted(offsets):
        if not groups or offset - min(groups[-1]) > 120:
            groups.append(set())
        groups[-1].add(offset)
    return groups


def assert_groups(database: Database, digest: str, offsets: tuple[int, ...]) -> None:
    """Check grouping, and that each packet has exactly one stored row and identity."""
    with database.session() as session:
        rows = list(
            session.scalars(
                select(ObservationHistoryRow).where(
                    ObservationHistoryRow.payload["fingerprint"].as_string() == digest
                )
            )
        )
        grouped: dict[str, set[int]] = {}
        for row in rows:
            assert row.counts_as_traffic and not row.possible_replay
            offset = int((row.received_at - NOW).total_seconds())
            grouped.setdefault(row.logical_id, set()).add(offset)
        actual = sorted(grouped.values(), key=lambda group: min(group))
        assert actual == expected_groups(offsets)
        used = set(session.scalars(select(ObservationHistoryRow.logical_id)))
        assert set(session.scalars(select(LogicalPacketRow.id))) == used


@pytest.mark.parametrize(
    "offsets",
    [
        # The boundary is inclusive, and the window stays anchored to its first copy.
        (0, 90, 120, 121),
        # Without its first copy, every later copy belongs to a different occurrence.
        (0, 100, 200, 300),
    ],
)
def test_two_minute_grouping_is_independent_of_projection_order(
    database: Database, offsets: tuple[int, ...]
) -> None:
    repository = seed(database)
    for index, order in enumerate(permutations(offsets)):
        digest = f"{index:064x}"
        for offset in order:
            data = replace(heard(NOW + timedelta(seconds=offset)), fingerprint=digest)
            apply(database, repository, delivery(f"{index}-{offset}", data))
        assert_groups(database, digest, offsets)


def test_repeated_late_arrivals_never_share_or_orphan_a_packet_identity(
    database: Database,
) -> None:
    repository = seed(database)
    # Each arrival precedes all others, so it moves every later anchor.
    arrivals = tuple(range(900, -1, -100))
    for count, offset in enumerate(arrivals, 1):
        apply(
            database,
            repository,
            delivery(f"late-{offset}", heard(NOW + timedelta(seconds=offset))),
        )
        assert_groups(database, "a" * 64, arrivals[:count])


def test_midnight_does_not_split_a_packet_and_a_later_repeat_is_new_traffic(
    database: Database,
) -> None:
    repository = seed(database)
    midnight = NOW.replace(hour=0)
    for index, at in enumerate(
        (
            midnight - timedelta(seconds=30),
            midnight + timedelta(seconds=30),
            midnight + timedelta(hours=1),
        )
    ):
        apply(database, repository, delivery(f"copy-{index}", heard(at)))
    statistics = workspace(database).statistics
    # Meshtastic would exclude the last copy as a possible replay. MeshCore does not.
    assert (statistics.logical_packets, statistics.receptions) == (2, 3)
    assert statistics.excluded_observations == 0


def test_content_is_compared_only_within_one_network_and_privacy_key(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("first", heard()))
    rotated = replace(heard(), fingerprint_kind=KEYED + "rotated")
    apply(database, repository, delivery("rotated", rotated))
    other = delivery("other-network", heard(), OTHER_COMPANION, OTHER_NETWORK)
    apply(database, repository, other)
    meshtastic = MeshObservation(
        NOW,
        0x12345678,
        0xFFFFFFFF,
        42,
        0x87654321,
        None,
        "text_message",
        1,
        "decoded_by_radio",
        "radio_reported",
        "live",
        False,
        3,
        3,
        -90.0,
        7.5,
        "a" * 64,
        KEYED + "fictional",
        connection="tcp",
    )
    apply(database, repository, delivery("meshtastic", meshtastic, RADIO, MESHTASTIC))
    result = read(database)
    assert len(result.packets) == len(result.receptions) == 4
    assert {node(SENDER), node(SENDER, OTHER_NETWORK)} <= stored_nodes(database)
    selected = workspace(database, WorkspaceFilters(protocol="meshcore"))
    assert selected.statistics.logical_packets == 3
    assert {row.protocol for row in selected.nodes} == {"meshcore"}


def test_content_lookup_uses_its_partial_index(database: Database) -> None:
    repository = seed(database)
    with database.session() as session:
        ensure_ingestion_partitions(session, (NOW.date(),))
        session.add_all(
            ObservationHistoryRow(
                received_at=NOW,
                receipt_id=f"filler-{index}",
                network_id=NETWORK,
                source_id=COMPANION,
                protocol="meshcore",
                packet_id=0,
                logical_id=f"filler-{index}",
                counts_as_traffic=True,
                possible_replay=False,
                notes=[],
                payload={
                    "fingerprint": f"{index:064x}",
                    "fingerprint_kind": KEYED + "fictional",
                },
            )
            for index in range(500)
        )
        session.flush()
        session.execute(text("ANALYZE observation_history"))
    lookups: list[tuple[str, Any]] = []

    def record(*values: Any) -> None:
        statement, parameters = values[2], values[3]
        if statement.startswith("SELECT") and "'fingerprint_kind'" in statement:
            lookups.append((statement, parameters))

    event.listen(database.engine, "before_cursor_execute", record)
    try:
        apply(database, repository, delivery("lookup", heard()))
    finally:
        event.remove(database.engine, "before_cursor_execute", record)
    assert len(lookups) == 1
    statement, parameters = lookups[0]
    with database.session() as session:
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = session.connection().exec_driver_sql("EXPLAIN " + statement, parameters)
        steps = [str(step) for step in plan.scalars()]
    assert any("Index Cond" in step and "fingerprint_kind" in step for step in steps), steps


def test_oversized_group_drops_explicitly_and_other_content_still_projects(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    monkeypatch.setattr(ingestion, "MAX_IDENTITY_RECORDS", 2)
    for index in range(2):
        assert apply(database, repository, delivery(f"{index}", heard()))["status"] == "projected"
    dropped = apply(database, repository, delivery("over", heard()))
    assert (dropped["status"], dropped["reason"]) == ("dropped", "identity_record_budget")
    other = replace(heard(), fingerprint="b" * 64)
    assert apply(database, repository, delivery("other", other))["status"] == "projected"
    with database.session() as session:
        row = session.get(IngestionReceiptRow, dropped["receipt_id"])
        assert row is not None and row.projected_at is not None
        assert row.drop_reason == "identity_record_budget"


# Link evidence


@pytest.mark.parametrize(
    "changes,evidence,linked",
    [
        ({}, "local_reception", True),
        ({"route_type": 0}, "local_reception", True),
        # A relayed copy measures the last relay, which no reference identifies.
        ({"path_refs": ("a1",)}, "relayed_reception", False),
        # A direct route consumes its path, so an empty one does not prove zero hops.
        ({"route_type": 2}, "relayed_reception", False),
        ({"route_type": 3}, "relayed_reception", False),
        ({"route_type": None}, "relayed_reception", False),
        ({"sender_key": None}, "local_reception", False),
        ({"sender_key": "0" * 64}, "local_reception", False),
        ({"gateway_key": None}, "local_reception", False),
        ({"sender_key": COMPANION_KEY}, "gateway_uplink", False),
    ],
)
def test_only_a_zero_hop_flood_from_an_established_sender_creates_an_edge(
    database: Database, changes: dict[str, Any], evidence: str, linked: bool
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("one", replace(heard(), **changes)))
    result = workspace(database)
    # Every variant is still counted traffic with its reported signal.
    assert result.statistics.logical_packets == result.statistics.receptions == 1
    copy = result.traffic[0].receptions[0]
    assert (copy.evidence, copy.snr_db) == (evidence, 7.5)
    assert [(row.transmitter, row.receiver, row.snr_db) for row in result.links] == (
        [(node(SENDER), node(COMPANION_KEY), 7.5)] if linked else []
    )
    assert node("0" * 64) not in stored_nodes(database)


def test_redelivered_copies_sample_one_receiver_once(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("first", heard()))
    again = replace(heard(NOW + timedelta(seconds=3)), snr_db=1.0)
    apply(database, repository, delivery("again", again))
    result = workspace(database)
    assert (result.statistics.receptions, result.statistics.link_samples) == (2, 1)
    assert (result.links[0].snr_db, result.links[0].observed_at) == (7.5, NOW)


def test_contradictory_sender_claims_stay_visible_without_an_edge(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("one", heard()))
    other = replace(logged(), sender_key=STRANGER)
    apply(database, repository, delivery("two", other, REPEATER))
    result = read(database)
    assert len(result.packets) == 1 and len(result.receptions) == 2
    assert result.packets[0].sender.startswith("unresolved:")
    assert "sender_claims_conflict" in result.packets[0].provenance
    assert result.links == ()


# Node metadata


@pytest.mark.parametrize("order", list(permutations(("contact", "advert", "later-contact"))))
def test_contacts_name_unknown_nodes_but_never_count_or_replace_a_heard_name(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    items = {
        "contact": contact(NOW - timedelta(hours=1), "Cached name"),
        "advert": advert(NOW, "Heard name", "b"),
        # An identical contact would describe nothing new, so this one adds a role.
        "later-contact": replace(
            contact(NOW + timedelta(hours=1), "Cached name"),
            key_claim=PublicKeyClaim(SENDER, "Cached name", role="repeater"),
        ),
    }
    for name in order:
        apply(database, repository, delivery(name, items[name]))
        if name == order[0]:
            first = next(row for row in workspace(database).nodes if row.id == node(SENDER))
            assert first.name == ("Heard name" if name == "advert" else "Cached name")
            assert (first.last_heard is not None) == (name == "advert")
    result = workspace(database)
    sender = next(row for row in result.nodes if row.id == node(SENDER))
    assert (sender.name, sender.last_heard) == ("Heard name", NOW)
    statistics = result.statistics
    assert (statistics.logical_packets, statistics.receptions) == (1, 1)
    assert statistics.excluded_observations == 2 and statistics.link_samples == 1
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None and identity.name_at == identity.metadata_at == NOW
        assert "fallback_metadata_unverified" not in identity.notes


def test_cached_record_with_the_same_digest_never_joins_heard_traffic(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("heard", heard()))
    cached = replace(contact(NOW + timedelta(seconds=1), "Cached"), fingerprint="a" * 64)
    apply(database, repository, delivery("cached", cached))
    status = replace(cached, ingest_class="local_report", sender_key=COMPANION_KEY)
    status = replace(status, key_claim=PublicKeyClaim(COMPANION_KEY, "Local radio"))
    apply(database, repository, delivery("status", status))
    result = workspace(database)
    assert len(result.traffic) == 3 and result.statistics.logical_packets == 1
    excluded = {row.evidence: row for item in result.traffic for row in item.receptions}
    assert set(excluded) == {"local_reception", "device_cache", "local_report"}
    assert excluded["local_report"].snr_db is None
    names = {row.id: row.name for row in result.nodes}
    assert names[node(COMPANION_KEY)] == "Local radio"


def described_advert(**changes: Any) -> MeshObservation:
    return replace(
        advert(NOW, "Claimed name", "b"),
        position=PositionSample(10.5, 20.25),
        telemetry=(TelemetryValue("battery", 3.9, "V"),),
        **changes,
    )


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param(
            {
                "sender_key": None,
                "authenticity": "plaintext",
                "notes": ("unverified_key_claim", "advert_signature_not_verified"),
            },
            id="unsigned",
        ),
        # Notes are optional context, so omitting them must not admit the claim.
        pytest.param(
            {"sender_key": None, "authenticity": "plaintext", "notes": ()},
            id="unsigned-without-note",
        ),
        pytest.param({"authenticity": "unverified", "notes": ()}, id="named-but-unverified"),
        pytest.param({"authenticity": "", "notes": ()}, id="authentication-absent"),
        # A note alone cannot authenticate a claim either.
        pytest.param({"authenticity": "plaintext"}, id="contradictory-note"),
        pytest.param({"sender_key": None, "notes": ()}, id="verified-without-sender"),
        pytest.param({"key_claim": None, "notes": ()}, id="verified-without-claim"),
        pytest.param({"sender_key": STRANGER, "notes": ()}, id="mismatched-sender"),
        pytest.param(
            {
                "sender_key": "0" * 64,
                "key_claim": PublicKeyClaim("0" * 64, "Claimed name"),
                "notes": (),
            },
            id="unset-key",
        ),
    ],
)
def test_unauthenticated_advert_is_unresolved_traffic_without_canonical_claims(
    database: Database, changes: dict[str, Any]
) -> None:
    repository = seed(database)
    data = described_advert(**changes)
    apply(database, repository, delivery("claim", data))
    # It is still one counted packet, attributed to the gateway that reported it.
    result = workspace(database)
    statistics = result.statistics
    assert (statistics.logical_packets, statistics.receptions) == (1, 1)
    assert statistics.link_samples == 0 and result.links == ()
    assert result.traffic[0].sender.startswith("unresolved:")
    evidence = read(database)
    (reception,) = evidence.receptions
    assert (reception.source_id, reception.receiver) == (COMPANION, node(COMPANION_KEY))
    assert (reception.snr_db, reception.rssi_dbm) == (7.5, -90.0)
    assert evidence.positions == () and evidence.links == ()
    # Only the gateway exists, and nothing from the claim describes it.
    assert stored_nodes(database) == {node(COMPANION_KEY)}
    (gateway,) = result.nodes
    assert (gateway.name, gateway.position) == (COMPANION_KEY[:12], None)
    with database.session() as session:
        identity = session.scalars(select(NodeIdentityRow)).one()
        assert (identity.native_key, identity.identity_state) == (COMPANION_KEY, "unverified")
        assert identity.metrics == [] and identity.name_at is None
        # The claim stays inspectable in history exactly as it was reported.
        row = session.scalars(select(ObservationHistoryRow)).one()
        assert row.native_key is None and row.counts_as_traffic
        assert row.payload["sender_key"] == data.sender_key
        assert row.payload["authenticity"] == data.authenticity
        claim = asdict(data.key_claim) if data.key_claim is not None else None
        assert row.payload["key_claim"] == claim
        assert row.payload["position"]["latitude"] == 10.5
        assert row.payload["telemetry"][0]["value"] == 3.9


def test_authenticated_advert_describes_its_sender_without_optional_notes(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("claim", described_advert(notes=())))
    result = workspace(database)
    claimed = next(row for row in result.nodes if row.id == node(SENDER))
    assert (claimed.name, claimed.last_heard) == ("Claimed name", NOW)
    assert claimed.position is not None
    assert (claimed.position.latitude, claimed.position.longitude) == (10.5, 20.25)
    assert claimed.position.precision_bits is None and claimed.position.fix_time is None
    assert result.traffic[0].sender == node(SENDER)
    assert [(row.transmitter, row.receiver) for row in result.links] == [
        (node(SENDER), node(COMPANION_KEY))
    ]
    with database.session() as session:
        sender = session.get(NodeIdentityRow, node(SENDER))
        gateway = session.get(NodeIdentityRow, node(COMPANION_KEY))
        assert sender is not None and sender.identity_state == "public_key_verified"
        assert sender.metrics[0]["value"] == 3.9
        # The signature covers its sender, never the gateway that forwarded it.
        assert gateway is not None and gateway.identity_state == "unverified"
        assert gateway.metrics == []


def test_older_delayed_advert_cannot_restore_an_earlier_name(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("new", advert(NOW, "New name", "b")))
    old = delivery("old", advert(NOW - timedelta(hours=2), "Old name", "e"))
    apply(database, repository, replace(old, delayed=True))
    result = workspace(database)
    assert next(row for row in result.nodes if row.id == node(SENDER)).name == "New name"
    assert result.statistics.logical_packets == 2


# Key trust


def encoded(key: str) -> str:
    return base64.b64encode(bytes.fromhex(key)).decode()


def test_verified_advert_establishes_one_trusted_key_for_its_sender_only(
    database: Database,
) -> None:
    repository, identities = seed(database), PostgresIdentityRepository(database)
    apply(database, repository, delivery("first", advert(NOW, "Heard name", "b")))
    trusted = identities.key(node(SENDER))
    assert (trusted.public_key, trusted.trust) == (encoded(SENDER), "signature_verified")
    assert trusted.revision == 1 and not trusted.conflict and not trusted.unverified_claim
    history = identities.history(node(SENDER), None, 10).entries
    assert [(row.public_key, row.trust, row.conflict) for row in history] == [
        (encoded(SENDER), "signature_verified", False)
    ]
    # The projection keeps the value that its earlier readers expect.
    data = PostgresSourceRepository(database).node_data(node(SENDER))
    assert data.identity_state == "public_key_verified"
    assert data.notes == ("advert_signature_verified",)

    # Repeated evidence and a cached contact change neither the revision nor the history.
    later = NOW + timedelta(hours=1)
    apply(database, repository, delivery("again", advert(later, "Heard name", "e")))
    apply(database, repository, delivery("contact", contact(later, "Cached name")))
    assert identities.key(node(SENDER)) == trusted
    assert identities.history(node(SENDER), None, 10).entries == history

    # The gateway only forwarded the signature.
    gateway = identities.key(node(COMPANION_KEY))
    assert (gateway.public_key, gateway.trust, gateway.revision) == (None, "unknown", 0)
    assert identities.history(node(COMPANION_KEY), None, 10).entries == ()


def test_unsigned_contacts_and_adverts_never_establish_trust(database: Database) -> None:
    repository, identities = seed(database), PostgresIdentityRepository(database)
    apply(database, repository, delivery("contact", contact(NOW, "Cached name")))
    unsigned = replace(advert(NOW, "Claimed name", "b"), authenticity="unverified")
    apply(database, repository, delivery("unsigned", unsigned))
    for key in (SENDER, COMPANION_KEY):
        view = identities.key(node(key))
        assert (view.public_key, view.trust, view.revision) == (None, "unknown", 0)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IdentityTrustRow)) == 0


def test_node_verified_before_trust_rows_is_trusted_and_keeps_its_baseline(
    database: Database,
) -> None:
    repository, identities = seed(database), PostgresIdentityRepository(database)
    apply(database, repository, delivery("contact", contact(NOW, "Cached name")))
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None and identity.public_key is None
        identity.identity_state = "public_key_verified"
        identity.notes = ["advert_signature_verified"]
    earlier = identities.key(node(SENDER))
    assert (earlier.public_key, earlier.trust) == (encoded(SENDER), "signature_verified")
    assert earlier.revision == 0 and not earlier.conflict
    apply(database, repository, delivery("advert", advert(NOW, "Heard name", "b")))
    assert identities.key(node(SENDER)).revision == 1
    history = identities.history(node(SENDER), None, 10).entries
    assert {row.action for row in history} == {"legacy_baseline", "observed_claim"}
    assert {(row.public_key, row.trust) for row in history} == {
        (encoded(SENDER), "signature_verified")
    }


def test_verified_adverts_never_relabel_an_operator_pin(database: Database) -> None:
    repository, identities = seed(database), PostgresIdentityRepository(database)
    apply(database, repository, delivery("first", advert(NOW, "Heard name", "b")))
    key = bytes.fromhex(SENDER)
    pinned = identities.pin_key(node(SENDER), key, 1, "owner", str(uuid4()))
    assert (pinned.trust, pinned.revision) == ("operator_pinned", 2)

    def assert_pinned() -> None:
        assert identities.key(node(SENDER)) == pinned
        data = PostgresSourceRepository(database).node_data(node(SENDER))
        assert data.identity_state == "operator_pinned"
        assert data.notes == ("advert_signature_verified",)

    second = advert(NOW + timedelta(hours=1), "Heard name", "d")
    apply(database, repository, delivery("second", second))
    assert_pinned()
    # The next advert repairs a projection that an earlier build relabeled.
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None
        identity.identity_state = "public_key_verified"
    third = advert(NOW + timedelta(hours=2), "Heard name", "e")
    apply(database, repository, delivery("third", third))
    assert_pinned()


def test_pin_committed_before_the_projector_locks_the_node_is_kept(database: Database) -> None:
    repository, identities = seed(database), PostgresIdentityRepository(database)
    apply(database, repository, delivery("contact", contact(NOW, "Cached name")))
    pins: list[int] = []

    def pin_before_lock(*values: Any) -> None:
        statement = values[2]
        if not pins and "FROM node_identity_projection" in statement and "FOR UPDATE" in statement:
            pins.append(0)
            view = identities.pin_key(node(SENDER), bytes.fromhex(SENDER), 0, "owner", str(uuid4()))
            pins[0] = view.revision

    event.listen(database.engine, "before_cursor_execute", pin_before_lock)
    try:
        # The projector has already read this node when it asks for the lock.
        apply(database, repository, delivery("advert", advert(NOW, "Heard name", "b")))
    finally:
        event.remove(database.engine, "before_cursor_execute", pin_before_lock)
    assert pins == [1]
    view = identities.key(node(SENDER))
    assert (view.trust, view.revision) == ("operator_pinned", 1)
    data = PostgresSourceRepository(database).node_data(node(SENDER))
    assert data.identity_state == "operator_pinned"
    assert "identity_claim_unverified" not in data.notes


# Sources and admission


@pytest.mark.parametrize(
    "source,capabilities",
    [
        (COMPANION, ["observe", "traffic", "signal", "contacts"]),
        (REPEATER, ["observe", "traffic", "local_status"]),
        (STATUS, ["observe", "local_status"]),
    ],
)
def test_first_observation_reports_the_configured_source_mode(
    database: Database, source: str, capabilities: list[str]
) -> None:
    repository = seed(database)
    status = replace(contact(NOW, "Local radio"), ingest_class="local_report")
    apply(database, repository, delivery("status", status, source))
    with database.session() as session:
        row = session.get(SourceProjection, source)
        assert row is not None and row.protocol == "meshcore"
        assert row.capabilities == capabilities and row.name == f"Name of {source}"


def test_invalid_source_mode_fails_instead_of_reporting_guessed_capabilities(
    database: Database,
) -> None:
    repository = seed(database)
    with database.session() as session:
        config = session.get(SourceConfigurationRow, COMPANION)
        assert config is not None
        config.settings = {**config.settings, "source_type": "room_server"}
    with pytest.raises(SourceError, match="invalid_meshcore_source_type"):
        apply(database, repository, delivery("one", heard()))
    with database.session() as session:
        assert session.get(SourceProjection, COMPANION) is None
        assert session.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 0


def test_receipt_retry_is_idempotent_and_changed_content_conflicts(database: Database) -> None:
    repository = seed(database)
    item = delivery("same", replace(heard(), path_refs=("0b0c",)))
    apply(database, repository, item)
    assert repository.append(item).duplicate
    assert apply(database, repository, item)["status"] == "duplicate"
    changed = replace(item.observation, path_refs=("0b0d",))
    with pytest.raises(IdempotencyConflict):
        repository.append(replace(item, observation=changed))
    assert len(read(database).receptions) == 1


def test_admission_rejects_a_protocol_that_its_source_or_network_cannot_carry(
    database: Database,
) -> None:
    repository = seed(database)
    meshtastic = MeshObservation(
        NOW, 1, 2, 3, 4, None, "x", 1, "x", "x", "live", False, 3, 3, None, None, "a" * 64, "x"
    )
    with database.session() as session:
        source = session.get(SourceConfigurationRow, OTHER_COMPANION)
        generation = session.get(SourceGenerationRow, (OTHER_COMPANION, 7))
        assert source is not None and generation is not None
        source.network_id = generation.network_id = MESHTASTIC
    for item in (
        delivery("meshcore-on-radio", heard(), RADIO, MESHTASTIC),
        delivery("meshtastic-on-companion", meshtastic),
        delivery("wrong-network", heard(), OTHER_COMPANION, MESHTASTIC),
    ):
        with pytest.raises(SourceError, match="ingestion_protocol_mismatch"):
            repository.append(item)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 0
        assert session.scalar(select(func.count()).select_from(CommittedWork)) == 0


def test_node_identity_keeps_the_full_key_within_the_catalog_limit() -> None:
    generated = "network-" + "0" * 32
    assert meshcore_node_id(generated, SENDER) == f"meshcore:{generated}:{SENDER}"
    assert len(meshcore_node_id("n" * 46, SENDER)) == 120
    with pytest.raises(SourceError, match="meshcore_network_id_limit"):
        meshcore_node_id("n" * 47, SENDER)
