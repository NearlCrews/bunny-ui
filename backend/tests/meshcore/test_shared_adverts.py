"""A cached advert that another node shares is traffic, but not news about its origin."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any

import pytest
from bunnyui.domain.ingestion import MeshObservation, TelemetryValue
from bunnyui.domain.observations import Node, Protocol
from bunnyui.domain.workspace import (
    PacketRecord,
    ReceptionRecord,
    ReplayBatch,
    SharedCopyReceptionRecord,
)
from bunnyui.domain.workspace_query import build_workspace
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.observations import encode_fixture
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui_fixture import fixture_batch
from sqlalchemy import select

from backend.tests.meshcore.test_advert_authentication import (
    COMPANION,
    COMPANION_KEY,
    MOVED,
    NETWORK,
    NOW,
    QUERY,
    REPEATER,
    REPEATER_KEY,
    SENDER,
    UNSCOPED,
    advert,
    app_data,
    apply,
    cached_contact,
    coordinates,
    heard,
    node,
    read,
    seed,
    sender_node,
    workspace,
)

HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)


def shared(payload: bytes, at: datetime = NOW) -> MeshObservation:
    """The repeater hears a copy that another node sent from its advert cache."""
    value = heard(payload, route=0, codes=UNSCOPED, gateway=REPEATER_KEY, at=at)
    assert "shared_advert_not_direct" in value.notes
    assert value.ingest_class == "live" and value.sender_key == SENDER
    return value


def with_battery(value: MeshObservation, volts: float) -> MeshObservation:
    return replace(value, telemetry=(TelemetryValue("battery", volts, "V"),))


def reception(id: str, at: datetime) -> ReceptionRecord:
    return ReceptionRecord(
        id,
        "packet",
        REPEATER,
        node(REPEATER_KEY),
        at,
        "serial",
        "live",
        "decoded_by_radio",
        "public_key_verified",
        False,
        None,
        None,
        "relayed_reception",
        True,
    )


def as_shared(row: ReceptionRecord) -> SharedCopyReceptionRecord:
    return SharedCopyReceptionRecord(**asdict(row))


# Domain contract


@pytest.mark.parametrize("shared_first", [True, False])
def test_query_counts_a_shared_copy_without_refreshing_its_sender(shared_first: bool) -> None:
    ordinary = reception("ordinary", NOW - MINUTE)
    copy = as_shared(reception("copy", NOW))
    rows = (copy, ordinary) if shared_first else (ordinary, copy)
    origin = Node(node(SENDER), "Hilltop", Protocol.MESHCORE, NETWORK, REPEATER)
    packet = PacketRecord("packet", "meshcore", NETWORK, origin.id, None, None, "advert", "")
    result = build_workspace("1", (origin,), (), ReplayBatch((packet,), rows), QUERY)
    assert result.nodes[0].last_heard == NOW - MINUTE
    assert result.traffic[0].reception_count == 2 and result.traffic[0].received_at == NOW
    alone = build_workspace("1", (origin,), (), ReplayBatch((packet,), (copy,)), QUERY)
    assert (alone.nodes[0].last_heard, alone.nodes[0].freshness) == (None, "unknown")
    assert alone.statistics.receptions == 1


def test_last_heard_fact_stays_out_of_saved_and_public_reception_fields() -> None:
    ordinary = reception("ordinary", NOW)
    assert ordinary.updates_sender_last_heard
    assert not as_shared(ordinary).updates_sender_last_heard
    assert asdict(as_shared(ordinary)) == asdict(ordinary)
    # Every start submits the fixture again under one permanent key. Another field
    # would make an existing installation reject it as an idempotency conflict.
    payload = encode_fixture(fixture_batch())
    assert {frozenset(row) for row in payload["replay"]["receptions"]} == {
        frozenset(
            {
                "id",
                "packet",
                "source_id",
                "receiver",
                "received_at",
                "connection",
                "ingest_class",
                "decode_state",
                "authenticity",
                "via_mqtt",
                "rssi_dbm",
                "snr_db",
                "evidence",
                "counts_as_traffic",
            }
        )
    }


# Last-heard time


@pytest.mark.integration
def test_shared_advert_alone_is_counted_from_a_sender_that_was_not_heard(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, "shared", shared(advert()), source=REPEATER)
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 1)
    assert result.statistics.excluded_observations == 0 and result.links == ()
    (traffic,) = result.traffic
    assert (traffic.sender, traffic.received_at) == (node(SENDER), NOW)
    (copy,) = traffic.receptions
    assert (copy.evidence, copy.ingest_class) == ("relayed_reception", "live")
    assert copy.counts_as_traffic and copy.snr_db == 7.5
    origin = sender_node(database)
    assert (origin.last_heard, origin.freshness) == (None, "unknown")


@pytest.mark.integration
@pytest.mark.parametrize("shared_first", [True, False])
def test_direct_copy_sets_its_own_time_beside_a_later_shared_copy(
    database: Database, shared_first: bool
) -> None:
    repository = seed(database)
    payload = advert()
    items = [
        ("direct", heard(payload, at=NOW - MINUTE), COMPANION),
        ("shared", shared(payload), REPEATER),
    ]
    for id, data, source in reversed(items) if shared_first else items:
        apply(database, repository, id, data, source=source)
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 2)
    assert sender_node(database).last_heard == NOW - MINUTE
    assert [(row.transmitter, row.receiver, row.observed_at) for row in result.links] == [
        (node(SENDER), node(COMPANION_KEY), NOW - MINUTE)
    ]


@pytest.mark.integration
@pytest.mark.parametrize("order", list(permutations(("shared", "relayed", "shared-again"))))
def test_only_the_ordinary_copy_in_a_mixed_group_refreshes_its_sender(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    payload = advert()
    items = {
        "shared": shared(payload, NOW - MINUTE),
        # A relayed copy still shows that its sender transmitted recently.
        "relayed": heard(payload, path=b"\xaa", gateway=REPEATER_KEY, at=NOW - MINUTE / 2),
        "shared-again": shared(payload, NOW),
    }
    for id in order:
        apply(database, repository, id, items[id], source=REPEATER)
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 3)
    assert result.links == ()
    assert sender_node(database).last_heard == NOW - MINUTE / 2


# Derived metadata


@pytest.mark.integration
@pytest.mark.parametrize("shared_first", [True, False])
@pytest.mark.parametrize("offset", [-HOUR, HOUR])
def test_shared_claims_never_displace_live_metadata(
    database: Database, shared_first: bool, offset: timedelta
) -> None:
    repository = seed(database)
    current = with_battery(heard(advert(app_data(b"New name", MOVED))), 3.9)
    old = shared(advert(app_data(b"Old name"), at=NOW - 24 * HOUR), NOW + offset)
    items = [
        ("live", current, COMPANION),
        ("shared", with_battery(old, 3.1), REPEATER),
    ]
    for id, data, source in reversed(items) if shared_first else items:
        apply(database, repository, id, data, source=source)
    origin = sender_node(database)
    assert (origin.name, coordinates(origin)) == ("New name", (43.0, -84.0))
    assert origin.last_heard == NOW
    assert origin.position is not None and origin.position.received_at == NOW
    # The old location stays in history with an age that nothing establishes.
    assert {(row.latitude, row.freshness == "unknown") for row in origin.position_history} == {
        (43.0, False),
        (42.0, True),
    }
    statistics = workspace(database).statistics
    assert (statistics.logical_packets, statistics.receptions) == (2, 2)
    assert statistics.excluded_observations == 0
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None and identity.identity_state == "public_key_verified"
        assert identity.name_at == identity.metadata_at == NOW
        assert "fallback_metadata_unverified" not in identity.notes
        (metric,) = identity.metrics
        assert (metric["value"], metric["ingest_class"]) == (3.9, "live")
        # Only the derived metadata is a fallback. Both receptions stay live.
        rows = session.scalars(select(ObservationHistoryRow)).all()
        assert [row.payload["ingest_class"] for row in rows] == ["live", "live"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("signed_at", "plausible"),
    [
        pytest.param(NOW - 24 * HOUR, True, id="plausible"),
        pytest.param(NOW + HOUR, False, id="future"),
    ],
)
def test_shared_claims_fill_unknown_metadata_with_an_honest_age(
    database: Database, signed_at: datetime, plausible: bool
) -> None:
    repository = seed(database)
    data = with_battery(shared(advert(at=signed_at)), 3.1)
    apply(database, repository, "shared", data, source=REPEATER)
    origin = sender_node(database)
    assert (origin.name, coordinates(origin)) == ("Hilltop", (42.0, -83.0))
    assert origin.last_heard is None and origin.position is not None
    # The advert's signed time is not a position fix time.
    assert (origin.position.freshness, origin.position.fix_time) == ("unknown", None)
    (position,) = read(database).positions
    assert (position.ingest_class, position.age_unknown) == ("cache", True)
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node(SENDER))
        assert identity is not None and identity.identity_state == "public_key_verified"
        assert identity.name_at is None and identity.metadata_at is None
        assert "name_from_fallback_metadata" in identity.notes
        metric: dict[str, Any] = identity.metrics[0]
        assert (metric["ingest_class"], metric["source_id"]) == ("cache", REPEATER)
        assert metric["age_unknown"] is not plausible
        assert metric["received_at"] == (signed_at.isoformat() if plausible else None)


@pytest.mark.integration
def test_shared_name_does_not_replace_another_cached_name(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "contact", cached_contact(NOW - HOUR))
    apply(database, repository, "shared", shared(advert()), source=REPEATER)
    assert sender_node(database).name == "Cached name"
    # Any live claim supersedes a fallback, including one received before it.
    live = heard(advert(app_data(b"Live name")), at=NOW - 2 * HOUR)
    apply(database, repository, "live", live, delayed=True)
    assert sender_node(database).name == "Live name"


@pytest.mark.integration
def test_ordinary_relayed_advert_still_follows_receive_time(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, "first", heard(advert(app_data(b"First name", MOVED))))
    # An older signed time is only a claim, so it does not reorder ordinary adverts.
    payload = advert(app_data(b"Second name"), at=NOW - 24 * HOUR)
    apply(database, repository, "second", heard(payload, path=b"\xaa", at=NOW + HOUR))
    origin = sender_node(database)
    assert (origin.name, coordinates(origin)) == ("Second name", (42.0, -83.0))
    assert origin.last_heard == NOW + HOUR
