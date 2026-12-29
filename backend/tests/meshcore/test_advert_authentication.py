"""Advertisement signatures, and the identity, metadata, and link evidence they support."""

import asyncio
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation, PositionSample
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSourceType
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.workspace import (
    ReplayBatch,
    TimeRange,
    Workspace,
    WorkspaceNode,
    WorkspaceQuery,
)
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.ingestion import (
    PostgresIngestionRepository,
    ensure_ingestion_partitions,
    project_observation,
    read_ingestion,
)
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.models import CommittedWork, NodeProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui_meshcore import codec
from bunnyui_meshcore.codec import (
    MAX_ADVERT_DATA_BYTES,
    Contact,
    contact_observation,
    decode_packet,
    verify_advertisement_signature,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
QUERY = WorkspaceQuery(range=TimeRange(NOW - timedelta(days=2), NOW + timedelta(days=2)))
NETWORK, COMPANION, REPEATER = "fictional-meshcore", "fictional-companion", "fictional-repeater"
SCOPED, UNSCOPED = b"\x01\x02\x00\x00", bytes(4)
HOME, MOVED = (42_000_000, -83_000_000), (43_000_000, -84_000_000)


def signer(index: int) -> Ed25519PrivateKey:
    """Fixed fictional material, unrelated to any physical device."""
    return Ed25519PrivateKey.from_private_bytes(bytes([index]) * 32)


def public_key(index: int) -> str:
    return signer(index).public_key().public_bytes_raw().hex()


SENDER, COMPANION_KEY, REPEATER_KEY = public_key(21), public_key(22), public_key(23)
SOURCES: tuple[tuple[str, MeshCoreSourceType, str], ...] = (
    (COMPANION, "companion", COMPANION_KEY),
    (REPEATER, "repeater_log", REPEATER_KEY),
)


def app_data(name: bytes = b"Hilltop", location: tuple[int, int] = HOME) -> bytes:
    fields = b"".join(value.to_bytes(4, "little", signed=True) for value in location)
    return b"\x92" + fields + name


def advert(
    app: bytes | None = None, *, key: int = 21, signed_by: int | None = None, at: datetime = NOW
) -> bytes:
    """Build the firmware's layout, whose signature omits only the signature itself."""
    data = app_data() if app is None else app
    head = bytes.fromhex(public_key(key)) + int(at.timestamp()).to_bytes(4, "little")
    return head + signer(key if signed_by is None else signed_by).sign(head + data) + data


def changed(payload: bytes, index: int) -> bytes:
    value = bytearray(payload)
    value[index] ^= 1
    return bytes(value)


def heard(
    payload: bytes,
    *,
    route: int = 1,
    path: bytes = b"",
    codes: bytes = SCOPED,
    gateway: str = COMPANION_KEY,
    at: datetime = NOW,
    known_keys: frozenset[str] = frozenset(),
) -> MeshObservation:
    scope = codes if route in {0, 3} else b""
    raw = bytes([4 << 2 | route]) + scope + bytes([len(path)]) + path + payload
    result = asyncio.run(
        decode_packet(
            raw,
            at,
            gateway_key=gateway,
            connection="serial",
            snr_db=7.5,
            rssi_dbm=-90.0,
            known_keys=known_keys,
        )
    )
    assert result.observation is not None and result.reason is None
    return result.observation


def assert_unverified(value: MeshObservation) -> None:
    assert value.sender_key is None and value.authenticity == "plaintext"
    notes = set(value.notes)
    assert {"sender_unresolved", "unverified_key_claim", "advert_signature_not_verified"} <= notes
    assert "advert_signature_verified" not in notes


# Signature and codec


def test_verifier_passes_the_firmware_message_to_the_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bytes, ...]] = []

    class Recorder:
        def __init__(self, key: bytes) -> None:
            self.key = key

        @classmethod
        def from_public_bytes(cls, data: bytes) -> Recorder:
            return cls(data)

        def verify(self, signature: bytes, data: bytes) -> None:
            calls.append((self.key, signature, data))

    monkeypatch.setattr(codec, "Ed25519PublicKey", Recorder)
    key, stamp, signature, app = bytes(range(32)), b"time", b"\x5a" * 64, app_data()
    assert verify_advertisement_signature(key + stamp + signature + app)
    assert calls == [(key, signature, key + stamp + app)]


def test_signature_must_cover_exactly_the_firmware_message() -> None:
    payload = advert()
    assert verify_advertisement_signature(payload)
    head, app = payload[:36], payload[100:]
    for message in (head[:32] + app, head, app, head + bytes(64) + app):
        assert not verify_advertisement_signature(head + signer(21).sign(message) + app)


def test_application_data_limit_is_inclusive() -> None:
    room = MAX_ADVERT_DATA_BYTES - len(app_data(b""))
    assert verify_advertisement_signature(advert(app_data(b"x" * room)))
    oversized = advert(app_data(b"x" * (room + 1)))
    assert not verify_advertisement_signature(oversized)
    # The packet is still visible traffic with a claim that nothing established.
    value = heard(oversized)
    assert_unverified(value)
    assert value.key_claim is not None and value.key_claim.public_key == SENDER


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        advert()[:32],
        advert()[:100],
        # Flags that promise a location and a feature field the advert does not hold.
        advert(b"\x12" + bytes(7)),
        advert(b"\x32" + bytes(9)),
        advert(app_data(b"x" * 24)),
    ],
)
def test_out_of_bounds_adverts_never_reach_the_library(
    payload: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Forbidden:
        @classmethod
        def from_public_bytes(cls, data: bytes) -> Forbidden:
            raise AssertionError(f"unexpected verification of {len(data)} key bytes")

    monkeypatch.setattr(codec, "Ed25519PublicKey", Forbidden)
    assert not verify_advertisement_signature(payload)


def test_valid_signature_establishes_the_sender_but_not_the_gateway() -> None:
    value = heard(advert())
    assert value.sender_key == SENDER and value.authenticity == "public_key_verified"
    assert value.gateway_key == COMPANION_KEY
    assert value.key_claim is not None
    assert (value.key_claim.public_key, value.key_claim.name) == (SENDER, "Hilltop")
    assert value.key_claim.role == "repeater"
    assert value.position is not None
    assert (value.position.latitude, value.position.longitude) == (42.0, -83.0)
    assert value.notes == ("advert_signature_verified",)


def test_signed_time_is_still_only_a_claim() -> None:
    value = heard(advert(at=NOW + timedelta(hours=1)))
    assert value.sender_key == SENDER and value.received_at == NOW
    assert (value.reported_at, value.reported_time_state) == (NOW + timedelta(hours=1), "future")


@pytest.mark.parametrize(
    "index",
    [
        pytest.param(0, id="key"),
        pytest.param(32, id="timestamp"),
        pytest.param(36, id="signature-start"),
        pytest.param(99, id="signature-end"),
        pytest.param(100, id="role"),
        pytest.param(101, id="position"),
        pytest.param(-1, id="name"),
    ],
)
def test_any_changed_field_leaves_a_visible_unverified_claim(index: int) -> None:
    payload = changed(advert(), index)
    value = heard(payload)
    assert_unverified(value)
    assert value.packet_type == "advert" and value.decode_state == "decoded_by_radio"
    assert value.key_claim is not None
    assert value.key_claim.public_key == payload[:32].hex()


def test_another_key_or_a_known_contact_does_not_establish_the_sender() -> None:
    value = heard(advert(signed_by=22), known_keys=frozenset({SENDER}))
    assert_unverified(value)
    assert "advert_key_matches_radio_contact" in value.notes


@pytest.mark.parametrize("payload", [advert(), changed(advert(), -1)])
def test_signatures_and_raw_adverts_are_never_kept(payload: bytes) -> None:
    value = heard(payload)
    for text in (json.dumps(asdict(value), default=str), json.dumps(encode_observation(value))):
        assert payload[36:100].hex() not in text
        assert payload[100:].hex() not in text


# Projection


def seed(database: Database) -> PostgresIngestionRepository:
    with database.session() as session:
        session.add(NetworkRow(id=NETWORK, name="Fictional mesh", protocol="meshcore"))
        session.flush()
        for source, mode, key in SOURCES:
            settings = MeshCoreSettings(
                name=source,
                network_id=NETWORK,
                source_type=mode,
                transport="serial",
                endpoint=f"/dev/{source}",
                expected_public_key=key,
                enabled=True,
            )
            session.add(
                SourceConfigurationRow(
                    id=source,
                    kind="meshcore",
                    network_id=NETWORK,
                    revision=1,
                    generation=7,
                    client_id=f"client-{source}",
                    settings=asdict(settings),
                )
            )
            session.add(
                SourceGenerationRow(
                    source_id=source,
                    generation=7,
                    network_id=NETWORK,
                    revision=1,
                    started_at=NOW - timedelta(days=2),
                )
            )
    return PostgresIngestionRepository(database)


def apply(
    database: Database,
    repository: PostgresIngestionRepository,
    id: str,
    data: MeshObservation,
    *,
    source: str = COMPANION,
    delayed: bool = False,
) -> None:
    delivery = IngestionDelivery(source, 7, 7, NETWORK, id, data, delayed=delayed)
    receipt = repository.append(delivery)
    with database.session() as session:
        work = session.get(CommittedWork, UUID(receipt.work_id))
        assert work is not None
        ensure_ingestion_partitions(session, (data.received_at.date(),))
        assert project_observation(session, work.payload)["status"] == "projected"
        work.processed_at = utc_now()


def node(key: str) -> str:
    return meshcore_node_id(NETWORK, key)


def read(database: Database) -> ReplayBatch:
    with database.session("REPEATABLE READ") as session:
        return read_ingestion(session, QUERY)


def workspace(database: Database) -> Workspace:
    return PostgresObservationRepository(database).read_workspace(QUERY)


def sender_node(database: Database) -> WorkspaceNode:
    return next(row for row in workspace(database).nodes if row.id == node(SENDER))


def identity_of(database: Database, key: str) -> tuple[str, set[str]]:
    with database.session() as session:
        row = session.get(NodeIdentityRow, node(key))
        assert row is not None and row.native_key == key
        return row.identity_state, set(row.notes)


def coordinates(row: WorkspaceNode) -> tuple[float, float] | None:
    return (row.position.latitude, row.position.longitude) if row.position else None


def cached_contact(at: datetime) -> MeshObservation:
    position = PositionSample(41.0, -82.0, origin="device_cache")
    contact = Contact(SENDER, "Cached name", "repeater", position, int(NOW.timestamp()), False)
    return contact_observation(contact, at, gateway_key=COMPANION_KEY, connection="serial")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("route", "path", "codes", "linked"),
    [
        pytest.param(1, b"", SCOPED, True, id="flood"),
        pytest.param(0, b"", SCOPED, True, id="scoped-flood"),
        pytest.param(1, b"\xaa", SCOPED, False, id="relayed-flood"),
        pytest.param(0, b"\xaa", SCOPED, False, id="relayed-scoped-flood"),
        # An unscoped transport code marks a copy that another node shared.
        pytest.param(0, b"", UNSCOPED, False, id="shared-flood"),
        pytest.param(3, b"", UNSCOPED, False, id="shared-direct"),
        pytest.param(2, b"", SCOPED, False, id="direct"),
        pytest.param(3, b"", SCOPED, False, id="scoped-direct"),
    ],
)
def test_verified_sender_is_linked_only_by_an_empty_flood_path(
    database: Database, route: int, path: bytes, codes: bytes, linked: bool
) -> None:
    repository = seed(database)
    apply(database, repository, "one", heard(advert(), route=route, path=path, codes=codes))
    result = read(database)
    (packet,), (reception,) = result.packets, result.receptions
    assert packet.sender == node(SENDER)
    assert packet.provenance.startswith("Advertisement signature verified for the sender key.")
    assert "Gateway, path, and signal values remain source reports." in packet.provenance
    assert reception.authenticity == "public_key_verified"
    assert reception.evidence == ("local_reception" if linked else "relayed_reception")
    assert [(row.transmitter, row.receiver, row.snr_db) for row in result.links] == (
        [(node(SENDER), node(COMPANION_KEY), 7.5)] if linked else []
    )
    for link in result.links:
        assert "verifies the sender key, not the receiving radio" in link.provenance
    # The signature travels with the content, so it promotes the sender on every route.
    state, notes = identity_of(database, SENDER)
    assert state == "public_key_verified"
    assert "advert_signature_verified" in notes and "identity_claim_unverified" not in notes
    # Forwarding a signed advert says nothing about the gateway that reported it.
    state, notes = identity_of(database, COMPANION_KEY)
    assert state == "unverified"
    assert "identity_claim_unverified" in notes and "advert_signature_verified" not in notes


@pytest.mark.integration
def test_unverified_advert_is_history_without_a_node_position_or_edge(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "forged", heard(changed(advert(), -1)))
    result = read(database)
    (packet,), (reception,) = result.packets, result.receptions
    assert packet.sender.startswith("unresolved:")
    assert packet.provenance.startswith("Source reports, not authenticated radio identity.")
    assert "advert_signature_not_verified" in packet.provenance
    assert reception.counts_as_traffic and reception.authenticity == "plaintext"
    assert result.positions == () and result.links == ()
    with database.session() as session:
        assert set(session.scalars(select(NodeProjection.id))) == {node(COMPANION_KEY)}
        assert set(session.scalars(select(NodeIdentityRow.id))) == {node(COMPANION_KEY)}
        row = session.scalars(select(ObservationHistoryRow)).one()
        # The claim stays inspectable where it was reported.
        assert row.native_key is None
        assert row.payload["key_claim"]["public_key"] == SENDER
        assert row.payload["position"] is not None


@pytest.mark.integration
def test_unverified_adverts_never_change_a_verified_node(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "valid", heard(advert()))
    before = identity_of(database, SENDER)
    forged = advert(app_data(b"Impostor", MOVED), signed_by=22)
    apply(database, repository, "forged", heard(forged, at=NOW + timedelta(hours=1)))
    row = sender_node(database)
    assert (row.name, coordinates(row), row.last_heard) == ("Hilltop", (42.0, -83.0), NOW)
    assert len(row.position_history) == 1
    assert identity_of(database, SENDER) == before
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None and identity.name_at == identity.metadata_at == NOW


@pytest.mark.integration
@pytest.mark.parametrize(
    ("signed_by", "changes"),
    [
        pytest.param(22, {}, id="unverified"),
        pytest.param(22, {"sender_key": SENDER}, id="unverified-but-attributed"),
        pytest.param(21, {"sender_key": REPEATER_KEY}, id="verified-for-another-sender"),
    ],
)
def test_refused_adverts_need_no_note_to_leave_a_verified_node_unchanged(
    database: Database, signed_by: int, changes: dict[str, str]
) -> None:
    repository = seed(database)
    apply(database, repository, "valid", heard(advert()))
    before = identity_of(database, SENDER)
    payload = advert(app_data(b"Impostor", MOVED), signed_by=signed_by)
    refused = replace(heard(payload, at=NOW + timedelta(hours=1)), notes=(), **changes)
    apply(database, repository, "refused", refused)
    row = sender_node(database)
    assert (row.name, coordinates(row), row.last_heard) == ("Hilltop", (42.0, -83.0), NOW)
    assert len(row.position_history) == 1
    assert identity_of(database, SENDER) == before
    result = read(database)
    assert len(result.packets) == len(result.receptions) == 2
    senders = sorted(packet.sender.partition(":")[0] for packet in result.packets)
    assert senders == ["meshcore", "unresolved"]
    # Only the valid advert supports an edge, and a mismatched sender gains no node.
    assert [(link.transmitter, link.observed_at) for link in result.links] == [(node(SENDER), NOW)]
    with database.session() as session:
        expected = {node(SENDER), node(COMPANION_KEY)}
        assert set(session.scalars(select(NodeProjection.id))) == expected


@pytest.mark.integration
def test_unverified_advert_does_not_describe_a_known_contact(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "contact", cached_contact(NOW))
    forged = heard(changed(advert(), -1), at=NOW + timedelta(minutes=1))
    apply(database, repository, "forged", forged)
    # A contact record alone is still accepted as a source-reported node.
    row = sender_node(database)
    assert (row.name, coordinates(row), row.last_heard) == ("Cached name", (41.0, -82.0), None)
    assert identity_of(database, SENDER)[0] == "unverified"
    assert read(database).links == ()


@pytest.mark.integration
@pytest.mark.parametrize("contact_first", [True, False])
def test_contact_cache_never_replaces_verified_metadata(
    database: Database, contact_first: bool
) -> None:
    repository = seed(database)
    offset = timedelta(hours=-1 if contact_first else 1)
    items = [("contact", cached_contact(NOW + offset)), ("valid", heard(advert()))]
    for id, data in items if contact_first else reversed(items):
        apply(database, repository, id, data)
    row = sender_node(database)
    assert (row.name, coordinates(row), row.last_heard) == ("Hilltop", (42.0, -83.0), NOW)
    state, notes = identity_of(database, SENDER)
    assert state == "public_key_verified" and "fallback_metadata_unverified" not in notes


@pytest.mark.integration
@pytest.mark.parametrize("newer_first", [True, False])
def test_verified_metadata_follows_receive_time_not_arrival_order(
    database: Database, newer_first: bool
) -> None:
    repository = seed(database)
    earlier = NOW - timedelta(hours=2)
    items = [
        ("older", heard(advert(app_data(b"Old name"), at=earlier), at=earlier), True),
        ("newer", heard(advert(app_data(b"New name", MOVED))), False),
    ]
    for id, data, delayed in reversed(items) if newer_first else items:
        apply(database, repository, id, data, delayed=delayed)
    row = sender_node(database)
    assert (row.name, coordinates(row), row.last_heard) == ("New name", (43.0, -84.0), NOW)


@pytest.mark.integration
def test_copies_of_one_signed_advert_link_only_the_direct_receiver(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "direct", heard(advert()))
    relayed = heard(advert(), path=b"\xaa", gateway=REPEATER_KEY, at=NOW + timedelta(seconds=5))
    apply(database, repository, "relayed", replace(relayed, snr_db=None), source=REPEATER)
    shared = heard(
        advert(), route=0, codes=UNSCOPED, gateway=REPEATER_KEY, at=NOW + timedelta(seconds=120)
    )
    apply(database, repository, "shared", shared, source=REPEATER)
    result = read(database)
    assert len(result.packets) == 1 and len(result.receptions) == 3
    assert result.packets[0].sender == node(SENDER)
    assert [(row.transmitter, row.receiver) for row in result.links] == [
        (node(SENDER), node(COMPANION_KEY))
    ]
    for gateway in (COMPANION_KEY, REPEATER_KEY):
        assert identity_of(database, gateway)[0] == "unverified"
    # The window stays anchored to the first copy, so the next one is new traffic.
    late = heard(advert(), path=b"\xaa", at=NOW + timedelta(seconds=121))
    apply(database, repository, "late", late)
    assert len(read(database).packets) == 2


@pytest.mark.integration
def test_a_gateway_is_verified_only_by_its_own_signed_advert(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "own", heard(advert(key=22)))
    result = read(database)
    assert identity_of(database, COMPANION_KEY)[0] == "public_key_verified"
    # A radio does not receive its own transmission.
    assert result.receptions[0].evidence == "gateway_uplink" and result.links == ()
