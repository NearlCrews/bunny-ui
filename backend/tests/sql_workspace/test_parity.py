"""SQL workspace reads must equal the domain's in-memory answer for the same records."""

import random
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import product

import pytest
from bunnyui.domain import workspace_query
from bunnyui.domain.ingestion import (
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    RouteReport,
)
from bunnyui.domain.observations import FixtureBatch, Node, Protocol
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    EVIDENCE_TYPES,
    MQTT_HOP,
    REFERENCE_TIME,
    LinkRecord,
    PositionRecord,
    ReplayBatch,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.storage import workspace as workspace_storage
from bunnyui.storage import workspace_links
from bunnyui.storage.database import Database
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.replay import ReplayPosition, encode_replay
from bunnyui.storage.source_tables import PositionRemovalRow
from bunnyui_fixture import fixture_batch
from bunnyui_fixture.scale import scale_batch

from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, seed
from backend.tests.sql_workspace.oracle import assert_parity
from backend.tests.sql_workspace.own_radio import OWN, mesh_with_own_radio, peer

pytestmark = pytest.mark.integration
NETWORK = "fictional-network"
SOURCES = ("fictional-source", "second-source")
NATIVES = (0x12345678, 0x20000001, 0x20000002, 0x20000003)
PERIODS = (
    TimeRange(NOW - timedelta(days=2), NOW + timedelta(hours=1)),
    TimeRange(NOW - timedelta(hours=6), NOW),
    TimeRange(NOW - timedelta(hours=3, minutes=7), NOW - timedelta(hours=3)),
    TimeRange(NOW - timedelta(hours=3), NOW - timedelta(hours=3) + timedelta(microseconds=5)),
)


def install(database: Database, batch: FixtureBatch) -> None:
    PostgresObservationRepository(database).submit_fixture(batch, "sql-workspace")
    with Projector(database) as projector:
        assert projector.run_once() == 1


# Authored records


FIXTURE_FILTERS = (
    WorkspaceFilters(),
    *(WorkspaceFilters(evidence=value) for value in EVIDENCE_TYPES),
    WorkspaceFilters(protocol="meshcore"),
    WorkspaceFilters(protocol="meshtastic", source="fixture-meshcore-companion"),
    WorkspaceFilters(network="fixture-meshcore"),
    WorkspaceFilters(source="fixture-mqtt"),
    WorkspaceFilters(source="fixture-mqtt", connection="serial"),
    WorkspaceFilters(source="fixture-mqtt", evidence="gateway_reported_reception"),
    WorkspaceFilters(connection="mqtt"),
    WorkspaceFilters(connection="tcp"),
    WorkspaceFilters(node="fixture-ridge"),
    WorkspaceFilters(node="fixture-repeater", evidence="traceroute"),
    WorkspaceFilters(search="fixture RIDGE"),
    WorkspaceFilters(search="nothing has this name"),
    WorkspaceFilters(watched=False),
    WorkspaceFilters(watched=True),
)


def test_every_fixture_selector_matches_the_domain(database: Database) -> None:
    install(database, fixture_batch())
    periods = (
        DEFAULT_RANGE,
        TimeRange(REFERENCE_TIME - timedelta(minutes=90), REFERENCE_TIME - timedelta(minutes=89)),
        TimeRange(REFERENCE_TIME - timedelta(days=3), REFERENCE_TIME + timedelta(days=1)),
    )
    for filters, period in product(FIXTURE_FILTERS, periods):
        assert_parity(database, WorkspaceQuery(filters, period), REFERENCE_TIME)


def test_authored_links_and_unknown_endpoints_match_the_domain(database: Database) -> None:
    batch = fixture_batch()
    replay = batch.replay
    assert replay is not None
    other = Node("other-node", "Other node", Protocol.MESHTASTIC, "other", batch.sources[0].id)
    base = replay.links[0]

    def link(id: str, minutes: int, **changes: object) -> LinkRecord:
        at = REFERENCE_TIME - timedelta(minutes=minutes)
        return replace(base, id=id, observed_at=at, **changes)

    links = (
        *replay.links,
        # Identical values from two sources: one independent value, but two links.
        link("cached-1", 80, snr_db=4.5),
        link("cached-2", 70, snr_db=4.5, source_id="fixture-mqtt", connection="mqtt"),
        link("cached-3", 60, snr_db=4.5, report_interval_seconds=60),
        link("cached-4", 50, snr_db=4.25),
        # Equal times are ordered by ID in code point order, not in locale order.
        link("a-tied", 40, snr_db=4.25, provenance="lower", report_interval_seconds=600),
        link("B-tied", 40, snr_db=1.0, provenance="upper"),
        link("cross-network", 30, receiver=other.id, reporter=other.id),
        link("foreign-reporter", 30, reporter=other.id),
        link("unknown-endpoint", 30, transmitter="absent-node"),
        # Listed with the age limit of a traced route, and no sample.
        link("mqtt-hop", 30, evidence=MQTT_HOP, snr_db=None),
        link("old-mqtt-hop", 180, evidence=MQTT_HOP, snr_db=None, source_id="fixture-mqtt"),
        link(
            "legacy-deliveries",
            20,
            evidence="traceroute",
            delivery_source_ids=("fixture-meshtastic-radio", "fixture-mqtt"),
        ),
        link(
            "paired-deliveries",
            20,
            evidence="local_reception",
            delivery_pairs=(("fixture-meshtastic-radio", "tcp"), ("fixture-mqtt", "mqtt")),
        ),
    )
    packet, reception = replay.packets[0], replay.receptions[0]
    packets = (
        *replay.packets,
        replace(packet, id="unknown", sender="unresolved:one", destination=None),
        replace(packet, id="half-known", sender="unresolved:two", destination=other.id),
    )
    receptions = (
        *replay.receptions,
        replace(reception, id="unknown-copy", packet="unknown", receiver=None),
        replace(reception, id="half-known-copy", packet="half-known", receiver=None),
        *(replace(reception, id=id, packet="unknown", receiver=None) for id in ("Z", "a", "é")),
    )
    install(
        database,
        replace(
            batch,
            nodes=(*batch.nodes, other),
            replay=replace(replay, links=links, packets=packets, receptions=receptions),
        ),
    )
    selected = (
        *FIXTURE_FILTERS,
        WorkspaceFilters(network="other"),
        WorkspaceFilters(node="other-node"),
        WorkspaceFilters(source="fixture-meshtastic-radio", connection="tcp"),
        # Each value belongs to a different delivery of the same link.
        WorkspaceFilters(source="fixture-mqtt", connection="tcp"),
        WorkspaceFilters(source="fixture-mqtt", connection="mqtt", evidence="local_reception"),
    )
    for filters in selected:
        assert_parity(database, WorkspaceQuery(filters), REFERENCE_TIME)


def test_authored_positions_and_overrides_match_the_domain(database: Database) -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    at = REFERENCE_TIME - timedelta(hours=30)

    def record(id: str, hours: float, longitude: float, **changes: object) -> PositionRecord:
        time = at + timedelta(hours=hours)
        base = PositionRecord(id, "fixture-base", longitude, 45.0, None, time, "authored")
        return replace(base, **changes)

    positions = (
        record("fine", 0, 11.0000001, precision_bits=32),
        record("coarse", 1, 11.0, precision_bits=10),
        record("replayed", 2, 90, ingest_class="possible_replay"),
        record("fallback", 3, 80, ingest_class="retained", age_unknown=True),
        record("bad-bits", 4, 70, precision_bits=40),
        record("bad-meters", 5, 70, precision_m=-1.0),
        record("half-unit", 6, 0.00000005, latitude=0.0),
        record("one-unit", 7, 0.0000001, latitude=0.0, node="fixture-repeater"),
        record("received-late", 8, 60, received_at=at + timedelta(hours=20)),
        *(record(f"many-{index}", 9 + index / 10, 12 + index / 100) for index in range(40)),
        record("fallback-only", 1, 50, node="fixture-ridge", ingest_class="cache"),
    )
    install(database, replace(batch, replay=replace(batch.replay, positions=positions)))
    with database.session() as session:
        for id, hours in (("a-tied", 10), ("B-tied", 10), ("last", 25)):
            manual = record(id, hours, 100 + hours, origin="operator_override")
            payload = encode_replay(ReplayBatch(positions=(manual,)))["positions"][0]
            session.add(
                ReplayPosition(
                    id=id, node=manual.node, observed_at=manual.observed_at, payload=payload
                )
            )
        for id, hours in (("removal", 15), ("same-time", 25)):
            time = at + timedelta(hours=hours)
            session.add(PositionRemovalRow(id=id, node_id="fixture-base", occurred_at=time))
    for hours in (0, 0.5, 1.5, 3.5, 6.5, 8.5, 12, 15, 15.5, 21, 25, 26):
        until = at + timedelta(hours=hours, microseconds=1)
        for length in (timedelta(minutes=40), timedelta(hours=20)):
            assert_parity(
                database, WorkspaceQuery(range=TimeRange(until - length, until)), REFERENCE_TIME
            )


def test_truncated_lists_keep_the_domains_totals_and_choices(database: Database) -> None:
    batch = scale_batch(node_count=5001, packet_count=201)
    install(database, batch)
    result = assert_parity(database, WorkspaceQuery(), REFERENCE_TIME)
    assert result.bounds.nodes_truncated and result.bounds.links_truncated
    assert result.bounds.traffic_truncated
    # Totals include the node that the bounded list leaves out.
    assert (result.statistics.nodes, result.statistics.positioned_nodes) == (5001, 5001)
    assert len(result.nodes) == 5000


def limit_lists(monkeypatch: pytest.MonkeyPatch, nodes: int, links: int) -> None:
    for module in (workspace_storage, workspace_query):
        monkeypatch.setattr(module, "NODE_LIMIT", nodes)
    for module in (workspace_storage, workspace_links, workspace_query):
        monkeypatch.setattr(module, "LINK_LIMIT", links)


@pytest.mark.parametrize("nodes", [2, 3, 5, 12, 13])
@pytest.mark.parametrize("links", [1, 3, 25, 28])
def test_own_links_at_any_limit_match_the_domain(
    database: Database, monkeypatch: pytest.MonkeyPatch, nodes: int, links: int
) -> None:
    own_links = (
        (OWN, peer(1), peer(1)),
        (peer(11), OWN, OWN),
        # Another radio reported this link, so it needs three places.
        (OWN, peer(10), peer(9)),
        # The own radio only reported this one, which is no link of its own.
        (peer(4), peer(8), OWN),
    )
    install(database, mesh_with_own_radio(12, 2, own_links))
    limit_lists(monkeypatch, nodes, links)
    for filters in (
        WorkspaceFilters(),
        WorkspaceFilters(node=OWN),
        # These searches match radios around the own one, but not the own one itself.
        WorkspaceFilters(search="Synthetic Node"),
        WorkspaceFilters(search="Node 0001"),
        WorkspaceFilters(search="Node 00009"),
        WorkspaceFilters(node=peer(4)),
    ):
        assert_parity(database, WorkspaceQuery(filters), REFERENCE_TIME)


# Configured sources


def random_observation(chooser: random.Random) -> MeshObservation:
    at = NOW - timedelta(seconds=chooser.randrange(8 * 3600))
    sender = chooser.choice(NATIVES)
    kind = chooser.choice(("text_message", "position", "neighborinfo", "traceroute", "nodeinfo"))
    ingest_class = chooser.choices(("live", "retained", "device_cache"), (8, 1, 1))[0]
    data = replace(
        observation(at),
        native_sender=sender,
        # Few packet IDs and digests produce copies, replays, and reuse.
        packet_id=chooser.randrange(1, 6),
        packet_type=kind,
        port=chooser.choice((1, None)),
        fingerprint=chooser.choice("ab") * 64,
        gateway_id=chooser.choice((0x87654321, sender, NATIVES[0], None)),
        ingest_class=ingest_class,
        connection=chooser.choice(("mqtt", "tcp", "bluetooth")),
        hop_limit=chooser.choice((2, 3, 3)),
        snr_db=chooser.choice((0.0, 2.25, 7.5, None)),
    )
    if kind == "neighborinfo":
        entries = tuple(NeighborEntry(native, chooser.choice((5.5, 6.25))) for native in (9, 10))
        interval = chooser.choice((None, 900, 14400))
        return replace(data, neighbors=NeighborReport(sender, entries, interval_seconds=interval))
    if kind == "traceroute":
        complete, unrequested = RouteReport((3,), (5, 7), (4,), (), 123), RouteReport((3, 4), (5,))
        route = chooser.choice((complete, complete, unrequested))
        return replace(data, native_destination=2, traceroute=route)
    if kind == "position":
        bits = chooser.choice((32, 13, None))
        origin = "device_cache" if ingest_class == "device_cache" else "position_packet"
        latitude = chooser.choice((42.1234567, 42.12, 0.0))
        return replace(data, position=PositionSample(latitude, 0.0, bits, origin=origin))
    if kind == "nodeinfo":
        name = chooser.choice(("Straße North", "STRASSE South", "100% relay_1", "İstanbul"))
        return replace(data, node_claim=NodeClaim(sender, name))
    return data


def store_random(database: Database, seed_value: int, count: int = 150) -> None:
    chooser = random.Random(seed_value)
    repository = seed(database, second_source=True)
    for index in range(count):
        repository.append(
            delivery(
                f"random-{index}",
                random_observation(chooser),
                source=chooser.choice(SOURCES),
                delayed=chooser.random() < 0.3,
            )
        )
    for index in range(3):
        # No known node can match these, so only selectors about nodes exclude them.
        silent = replace(observation(), native_sender=None, native_destination=None)
        repository.append(delivery(f"silent-{index}", replace(silent, gateway_id=None)))
    with Projector(database) as projector:
        while projector.run_once():
            pass
    with database.session() as session:
        node = session.get(NodeProjection, mesh_node_id(NETWORK, NATIVES[1]))
        assert node is not None
        node.watched = True


@pytest.mark.parametrize("seed_value", [1, 2, 3])
def test_random_configured_history_matches_the_domain(
    database: Database, monkeypatch: pytest.MonkeyPatch, seed_value: int
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    store_random(database, seed_value)
    filters = (
        WorkspaceFilters(),
        *(WorkspaceFilters(evidence=value) for value in EVIDENCE_TYPES),
        *(WorkspaceFilters(source=value) for value in SOURCES),
        WorkspaceFilters(connection="tcp"),
        WorkspaceFilters(connection="serial"),
        WorkspaceFilters(source=SOURCES[0], connection="tcp", evidence="reported_neighbor"),
        WorkspaceFilters(source=SOURCES[1], connection="mqtt", evidence="traceroute"),
        WorkspaceFilters(protocol="meshtastic"),
        WorkspaceFilters(protocol="meshcore"),
        WorkspaceFilters(network="other-network"),
        WorkspaceFilters(node=mesh_node_id(NETWORK, NATIVES[0])),
        WorkspaceFilters(node=mesh_node_id(NETWORK, NATIVES[0]), connection="bluetooth"),
        WorkspaceFilters(watched=True),
        WorkspaceFilters(watched=False, source=SOURCES[0]),
        *(WorkspaceFilters(search=value) for value in ("strasse", "STRAßE", "%", "_1", "i̇st")),
    )
    for selected, period in product(filters, PERIODS):
        assert_parity(database, WorkspaceQuery(selected, period), NOW)


def test_packets_across_either_range_edge_use_only_copies_inside_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    repository = seed(database, second_source=True)
    base = observation()
    reports = {
        "neighbor": replace(
            base,
            packet_type="neighborinfo",
            port=71,
            neighbors=NeighborReport(NATIVES[0], (NeighborEntry(9, 5.5),)),
        ),
        "route": replace(
            base,
            packet_id=43,
            packet_type="traceroute",
            port=70,
            native_destination=2,
            traceroute=RouteReport((3,), (5, 7), (4,), (), 123),
        ),
    }
    richer = replace(reports["route"], traceroute=RouteReport((3,), (5, 7), (4, 5), (1, 2, 3), 123))
    for name, data in reports.items():
        for index, source in enumerate((SOURCES[0], SOURCES[1], SOURCES[0])):
            copy = richer if name == "route" and index == 1 else data
            at = NOW + timedelta(minutes=2 * index)
            changed = replace(copy, received_at=at, snr_db=1.5 + index, connection="tcp")
            repository.append(delivery(f"{name}-{index}", changed, source=source))
    with Projector(database) as projector:
        projector.run_once()

    def period(start: float, stop: float) -> TimeRange:
        return TimeRange(NOW + timedelta(minutes=start), NOW + timedelta(minutes=stop))

    filters = (WorkspaceFilters(), *(WorkspaceFilters(source=value) for value in SOURCES))
    for limits in ((-1, 6), (1, 6), (-1, 3), (1, 3), (3, 6), (2, 4), (0, 2)):
        for selected in filters:
            assert_parity(database, WorkspaceQuery(selected, period(*limits)), NOW)
    # The first copy is outside this range, so the second one supplies the sample.
    inside = assert_parity(database, WorkspaceQuery(range=period(1, 3)), NOW)
    assert {link.source_id for link in inside.links} == {SOURCES[1]}
    assert {link.observed_at for link in inside.links} == {NOW + timedelta(minutes=2)}


def test_replayed_positions_stay_in_history_but_never_in_effect(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    repository = seed(database)
    first = replace(observation(NOW - timedelta(hours=5)), position=PositionSample(10, 20, 32))
    times: list[datetime] = [first.received_at + timedelta(minutes=20 + i) for i in range(40)]
    repository.append(delivery("first", first))
    for index, at in enumerate(times):
        # Invalid precision must not take a place among the newest reports.
        bits = 40 if index == 39 else 32
        copy = replace(first, received_at=at, position=PositionSample(10, 20, bits))
        repository.append(delivery(f"replay-{index}", copy))
    with Projector(database) as projector:
        projector.run_once()
    result = assert_parity(
        database, WorkspaceQuery(range=TimeRange(NOW - timedelta(days=1), NOW)), NOW
    )
    node = next(row for row in result.nodes if row.id == mesh_node_id(NETWORK, NATIVES[0]))
    assert node.position is not None and node.position.received_at == first.received_at
    assert len(node.position_history) == 32
    assert node.position_history[0].received_at == times[38]
