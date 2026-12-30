"""Which stored packets are notable, and which paths their records support."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import Command, EvidenceKind
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation, RouteReport
from bunnyui.domain.movements import MAX_MOVEMENTS, Movement, MovementPage
from bunnyui.domain.rollups import ROLLUP_VERSION
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.domain.workspace import MQTT_HOP
from bunnyui.services.movements import MovementService
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import LinkFact
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.movements import PostgresMovementRepository
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.rollup_tables import RollupPacketRow
from bunnyui.storage.rule_tables import RuleRuntimeRow
from bunnyui.storage.snapshot import read_snapshot
from bunnyui.storage.source_tables import SourceConfigurationRow
from sqlalchemy import event, select, text

from backend.tests.commands import test_command_repository as commands
from backend.tests.commands.test_command_repository import Bench
from backend.tests.evidence.support import downgrade
from backend.tests.history_api.support import expect_problem, open_harness
from backend.tests.meshcore import test_projection as meshcore
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

pytestmark = pytest.mark.integration
bench = commands.bench
NETWORK = "fictional-network"
SENDER, GATEWAY, FAR, HOP = 0x12345678, 0x87654321, 0x0000BEEF, 0x00000009
HOUR = timedelta(hours=1)


class Mesh:
    """One fictional network that stores each packet as soon as it is heard."""

    def __init__(self, database: Database) -> None:
        self.database, self._repository = database, seed(database, second_source=True)
        self._copies = 0

    def hear(self, before: timedelta, **changes: Any) -> None:
        source = changes.pop("source", "fictional-source")
        data = replace(observation(NOW - before), **changes)
        self._copies += 1
        item = delivery(f"copy-{self._copies}", data, source=source)
        assert apply(self.database, self._repository, item)["status"] != "dropped"

    def packet(self, before: timedelta, packet_id: int, **changes: Any) -> None:
        """Hear a packet whose type is not notable by itself."""
        kind = {"packet_type": "position", "port": 3, "fingerprint": f"{packet_id:064x}"}
        self.hear(before, packet_id=packet_id, **{**kind, **changes})

    def page(self, after: datetime | None = None) -> MovementPage:
        return read(self.database, NOW, after)


def read(database: Database, now: datetime, after: datetime | None = None) -> MovementPage:
    return PostgresMovementRepository(database, lambda: now).movements(after)


def one(page: MovementPage) -> Movement:
    assert len(page.movements) == 1, page.movements
    return page.movements[0]


def node(number: int, network: str = NETWORK) -> str:
    return mesh_node_id(network, number)


@pytest.fixture
def mesh(database: Database) -> Mesh:
    return Mesh(database)


def seconds(value: float) -> timedelta:
    return timedelta(seconds=value)


# Paths


def test_a_message_names_each_radio_that_heard_it_and_how(mesh: Mesh) -> None:
    mesh.hear(seconds(50))
    mesh.hear(seconds(48), source="second-source", gateway_id=FAR, connection="tcp", hop_limit=1)
    # A broker's copy of a relayed packet does not say where the packet was in the air.
    mesh.hear(seconds(47), gateway_id=0x000000AA, hop_limit=2)

    page = mesh.page()
    found = one(page)
    assert (found.kind, found.at, found.sender) == ("message", NOW - seconds(50), node(SENDER))
    assert (found.destination, found.to_everyone, found.internet_only) == (None, True, False)
    assert [(item.receiver, item.direct, item.unknown_hops) for item in found.hearings] == [
        (node(GATEWAY), True, None),
        (node(FAR), False, 2),
    ]
    assert [item.evidence for item in found.hearings] == [
        "gateway_reported_reception",
        "relayed_reception",
    ]
    assert {item.id for item in page.nodes} == {node(SENDER), node(GATEWAY), node(FAR)}


@pytest.mark.parametrize("changes", [{"via_mqtt": True}, {"hop_limit": 1}, {"gateway_id": SENDER}])
def test_a_packet_from_the_internet_names_no_receiver(mesh: Mesh, changes: dict[str, Any]) -> None:
    mesh.hear(seconds(10), native_destination=FAR, **changes)

    found = one(mesh.page())
    assert (found.hearings, found.internet_only) == ((), True)
    assert (found.destination, found.to_everyone) == (node(FAR), False)


def test_unusable_hop_counts_stay_unknown(mesh: Mesh) -> None:
    mesh.hear(seconds(10), connection="tcp", hop_start=0, hop_limit=0)

    assert [(item.direct, item.unknown_hops) for item in one(mesh.page()).hearings] == [
        (False, None)
    ]


@pytest.mark.parametrize("request_id", [1, 0xFFFFFFFF])
def test_a_traced_route_keeps_its_order_its_gaps_and_its_open_end(
    mesh: Mesh, request_id: int
) -> None:
    trace = {"packet_type": "traceroute", "port": 70}
    mesh.hear(
        seconds(30), **trace, packet_id=request_id, fingerprint="1" * 64, native_destination=FAR
    )
    # The reply travels from the traced node. Its return path has not reached the end yet.
    mesh.hear(
        seconds(20),
        **trace,
        packet_id=2,
        fingerprint="2" * 64,
        native_sender=FAR,
        native_destination=SENDER,
        connection="tcp",
        hop_start=3,
        hop_limit=1,
        traceroute=RouteReport((HOP, 0xFFFFFFFF), (4.0, 0.0, 6.0), (HOP,), (3.0,), request_id),
    )

    answer, request = mesh.page().movements
    assert (request.kind, request.routes) == ("route_request", ())
    assert answer.kind == "route"
    forward, back = answer.routes
    assert (forward.direction, forward.complete) == ("forward", True)
    assert forward.nodes == (node(SENDER), node(HOP), None, node(FAR))
    assert forward.native_ids == (f"!{SENDER:08x}", f"!{HOP:08x}", None, f"!{FAR:08x}")
    assert forward.snr_db == (4.0, 0.0, 6.0)
    assert (forward.observed_at, forward.source_id) == (NOW - seconds(20), "fictional-source")
    assert (back.direction, back.complete) == ("reverse", False)
    assert back.nodes == (node(FAR), node(HOP))
    assert back.snr_db == (3.0,)
    assert (back.observed_at, back.source_id) == (NOW - seconds(20), "fictional-source")


def test_a_hop_over_mqtt_is_named_and_is_its_own_kind_of_link(mesh: Mesh) -> None:
    reply = {"packet_type": "traceroute", "port": 70, "native_sender": FAR}
    mesh.hear(
        seconds(20),
        **reply,
        packet_id=2,
        native_destination=SENDER,
        connection="tcp",
        via_mqtt=True,
        traceroute=RouteReport(
            (HOP,), (0.0, None), (), (None,), 1, forward_mqtt=(False, True), reverse_mqtt=(True,)
        ),
    )

    forward, back = one(mesh.page()).routes
    assert (forward.snr_db, forward.mqtt) == ((0.0, None), (False, True))
    assert (back.snr_db, back.mqtt) == ((None,), (True,))
    with mesh.database.session() as session:
        links = session.scalars(
            select(LinkFact).where(LinkFact.evidence.in_(("traceroute", MQTT_HOP)))
        ).all()
    found = {(link.evidence, link.transmitter, link.receiver, link.snr_db) for link in links}
    assert found == {
        ("traceroute", node(SENDER), node(HOP), 0.0),
        (MQTT_HOP, node(HOP), node(FAR), None),
        (MQTT_HOP, node(FAR), node(SENDER), None),
    }
    assert len(links) == 3


def test_a_later_route_stays_visible_without_giving_other_copies_its_links(
    mesh: Mesh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.movements.MAX_COPIES", 1)
    packet = {
        "packet_type": "traceroute",
        "port": 70,
        "native_sender": FAR,
        "native_destination": SENDER,
    }
    mesh.hear(seconds(20), **packet, source="second-source")
    mesh.hear(
        seconds(19),
        **packet,
        traceroute=RouteReport((HOP,), (4.0, 5.0), (), (), 1),
    )
    with mesh.database.session() as session:
        links = session.scalars(select(LinkFact).where(LinkFact.evidence == "traceroute")).all()
    assert len(links) == 2
    assert all(
        link.delivery_pairs == [{"source": "fictional-source", "connection": "mqtt"}]
        for link in links
    )
    movement = one(mesh.page())
    assert movement.kind == "route"
    assert movement.routes[0].nodes == (node(SENDER), node(HOP), node(FAR))


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "existing"])
def test_a_selected_route_without_drawable_hops_survives_the_copy_limit(
    mesh: Mesh, monkeypatch: pytest.MonkeyPatch, upgrade: bool
) -> None:
    monkeypatch.setattr("bunnyui.storage.movements.MAX_COPIES", 1)
    packet = {
        "packet_type": "traceroute",
        "port": 70,
        "native_sender": FAR,
        "native_destination": SENDER,
    }
    mesh.hear(
        seconds(20),
        **packet,
        source="second-source",
        traceroute=RouteReport((), (4.0,), (), (), 1),
    )
    mesh.hear(
        seconds(19),
        **packet,
        traceroute=RouteReport((0xFFFFFFFF,), (None, None), (), (), 1),
    )
    if upgrade:
        downgrade(mesh.database, "20261229_26")
        migrate(mesh.database)
    forward = one(mesh.page()).routes[0]
    assert forward.nodes == (node(SENDER), None, node(FAR))
    assert forward.native_ids == (f"!{SENDER:08x}", None, f"!{FAR:08x}")


# What is notable


def test_routine_packets_and_repeated_reports_are_not_notable(mesh: Mesh) -> None:
    mesh.packet(2 * HOUR, 1)
    routine = {"position": 3, "nodeinfo": 4, "routing": 5, "telemetry": 67, "neighborinfo": 71}
    for index, (packet_type, port) in enumerate(routine.items(), 10):
        mesh.packet(seconds(60 + index), index, packet_type=packet_type, port=port)
    mesh.hear(seconds(30), ingest_class="device_cache", connection="tcp")

    assert mesh.page().movements == ()


def test_a_radio_appears_when_it_is_heard_for_the_first_time(mesh: Mesh) -> None:
    mesh.packet(seconds(90), 1)
    mesh.packet(seconds(60), 2)

    found = one(mesh.page())
    assert (found.kind, found.sender, found.heard_before) == ("appeared", node(SENDER), None)
    assert found.at == NOW - seconds(90)
    # The first packet stays the event, so a later packet does not announce the radio again.
    assert mesh.page(NOW - seconds(5)).movements == ()


@pytest.mark.parametrize(("silence", "returned"), [(7 * HOUR, True), (5 * HOUR, False)])
def test_a_radio_returns_after_six_hours(mesh: Mesh, silence: timedelta, returned: bool) -> None:
    mesh.packet(silence, 1)
    # Another radio shows that somebody listened during the silence, and stays known.
    for index, before in enumerate((5.5 * HOUR, HOUR)):
        mesh.packet(before, 20 + index, native_sender=FAR)
    mesh.packet(seconds(60), 2)

    movements = mesh.page().movements
    assert [(item.kind, item.heard_before) for item in movements] == (
        [("appeared", NOW - silence)] if returned else []
    )


def test_a_silence_counts_only_while_somebody_listened(mesh: Mesh) -> None:
    mesh.packet(7 * HOUR, 1)
    mesh.packet(seconds(60), 2)

    assert mesh.page().movements == ()


def test_a_radio_whose_detail_is_retired_is_not_new(mesh: Mesh) -> None:
    day = (NOW - timedelta(days=60)).replace(hour=0)
    mesh.packet(4 * HOUR, 1, native_sender=FAR)
    mesh.packet(seconds(60), 2)
    with mesh.database.session() as session:
        session.add(
            RollupPacketRow(
                version=ROLLUP_VERSION,
                grain="daily",
                bucket_start=day,
                scope="sender",
                network_id="",
                packet_type="",
                sender=node(SENDER),
                packets=3,
            )
        )

    assert one(mesh.page()).heard_before == day


def test_the_connected_radio_does_not_appear(mesh: Mesh) -> None:
    with mesh.database.session() as session:
        source = session.get(SourceConfigurationRow, "second-source")
        assert source is not None
        source.kind = "direct"
        source.settings = {**source.settings, "expected_node_id": f"!{SENDER:08x}"}
    mesh.packet(seconds(60), 1)

    assert mesh.page().movements == ()


# Pages


def test_a_page_reads_what_is_new_and_repeats_only_the_last_minute(mesh: Mesh) -> None:
    for before in (16 * 60, 14 * 60, 100, 30):
        mesh.hear(seconds(before), packet_id=before, fingerprint=f"{before:064x}")

    page = mesh.page()
    assert [item.at for item in page.movements] == [
        NOW - seconds(before) for before in (30, 100, 14 * 60)
    ]
    assert datetime.fromisoformat(page.cursor) == NOW
    assert one(mesh.page(NOW)).at == NOW - seconds(30)
    # A cursor of the future or of last week changes neither the start nor the oldest time.
    assert one(mesh.page(NOW + HOUR)).at == NOW - seconds(30)
    assert mesh.page(NOW - timedelta(days=7)) == page


def test_a_page_is_bounded_and_says_so(mesh: Mesh) -> None:
    for index in range(MAX_MOVEMENTS + 2):
        mesh.hear(seconds(200 - index), packet_id=index + 1, fingerprint=f"{index:064x}")

    page = mesh.page()
    assert (len(page.movements), page.truncated) == (MAX_MOVEMENTS, True)
    assert page.movements[0].at == NOW - seconds(200 - MAX_MOVEMENTS - 1)


def test_many_new_radios_also_say_that_there_are_more(mesh: Mesh) -> None:
    for index in range(MAX_MOVEMENTS + 1):
        mesh.packet(seconds(200 - index), index + 1, native_sender=0x100 + index)

    page = mesh.page()
    assert {item.kind for item in page.movements} == {"appeared"}
    assert (len(page.movements), page.truncated) == (MAX_MOVEMENTS, True)


def test_radios_that_nobody_missed_do_not_hide_that_there_are_more(mesh: Mesh) -> None:
    for index in range(MAX_MOVEMENTS + 1):
        sender = {"native_sender": 0x100 + index}
        mesh.packet(8 * HOUR - seconds(index), index + 1, **sender)
        mesh.packet(seconds(200 - index), 1000 + index, **sender)

    # Nobody listened during the silence, so none of them returned. Others were not looked at.
    page = mesh.page()
    assert (page.movements, page.truncated) == ((), True)


def test_authored_records_show_nothing(mesh: Mesh) -> None:
    mesh.hear(seconds(10))
    with mesh.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True

    assert mesh.page().movements == ()


# Requests of BunnyUI


RADIO, TARGET = node_number(commands.RADIO_NODE), node_number(commands.TARGET_NODE)
OBSERVER = node_number(commands.GATEWAY_NODE)


def store(bench: Bench, source: str, data: MeshObservation) -> None:
    item = IngestionDelivery(
        source, 1, 1, commands.NETWORK, f"{source}-{data.packet_id}-{data.gateway_id}", data
    )
    apply(bench.database, commands_ingestion(bench), item)


def commands_ingestion(bench: Bench) -> Any:
    from bunnyui.storage.ingestion import PostgresIngestionRepository

    return PostgresIngestionRepository(bench.database)


def outgoing(bench: Bench, command: Command, **changes: Any) -> MeshObservation:
    assert command.dispatch is not None
    data = replace(
        observation(bench.clock.now),
        native_sender=RADIO,
        native_destination=TARGET,
        packet_id=command.dispatch.packet_id,
        gateway_id=OBSERVER,
        packet_type="traceroute",
        port=70,
    )
    return replace(data, **changes)


def answered(bench: Bench, command: Command) -> None:
    """Receive the reply as a session does: one time for the evidence and the packet."""
    assert command.dispatch is not None
    route = RouteReport((HOP,), (4.0, 5.0), (), (6.0,), command.dispatch.packet_id)
    evidence = replace(bench.evidence(command, EvidenceKind.REPLY), packet_type="traceroute")
    bench.record(command, replace(evidence, traceroute=route))
    reply = outgoing(
        bench,
        command,
        native_sender=TARGET,
        native_destination=RADIO,
        packet_id=77,
        gateway_id=RADIO,
        connection="tcp",
        fingerprint="b" * 64,
        traceroute=route,
    )
    store(bench, commands.SOURCE, reply)


def test_a_trace_moves_once_when_sent_and_again_when_answered(bench: Bench) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    sent = one(read(bench.database, bench.clock.now))
    assert (sent.id, sent.kind, sent.command_id) == (
        command.request.id,
        "route_request",
        command.request.id,
    )
    assert (sent.sender, sent.destination) == (
        node(RADIO, commands.NETWORK),
        node(TARGET, commands.NETWORK),
    )
    assert (sent.hearings, sent.internet_only, sent.by_rule) == ((), False, False)

    bench.clock.advance(2)
    store(bench, commands.BROKER, outgoing(bench, command))
    heard = one(read(bench.database, bench.clock.now))
    assert heard.id == sent.id
    assert [item.receiver for item in heard.hearings] == [node(OBSERVER, commands.NETWORK)]

    bench.clock.advance(90)
    # Nothing about the request changed since, so a later page does not repeat it.
    assert read(bench.database, bench.clock.now, bench.clock.now).movements == ()


def test_an_answer_names_the_command_that_it_answers(bench: Bench) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    bench.clock.advance(8)
    answered(bench, command)

    page = read(bench.database, bench.clock.now)
    answer, request = page.movements
    assert request.id == command.request.id
    assert (answer.kind, answer.command_id, answer.operation) == (
        "route",
        command.request.id,
        "traceroute",
    )
    assert [(path.direction, len(path.nodes), path.complete) for path in answer.routes] == [
        ("forward", 3, True),
        ("reverse", 2, True),
    ]


def test_a_request_of_a_rule_and_its_answer_are_notable(bench: Bench) -> None:
    command = bench.dispatched(bench.request())
    with bench.database.session() as session:
        row = session.get(CommandRow, command.request.id)
        assert row is not None
        row.rule_id = "fictional-rule"
    bench.clock.advance(5)
    bench.record(command, bench.evidence(command, EvidenceKind.REPLY))
    reply = outgoing(
        bench,
        command,
        native_sender=TARGET,
        native_destination=RADIO,
        packet_id=78,
        gateway_id=RADIO,
        connection="tcp",
        packet_type="nodeinfo",
        port=4,
    )
    store(bench, commands.SOURCE, reply)

    answer, request = read(bench.database, bench.clock.now).movements
    assert [(item.kind, item.operation, item.by_rule) for item in (request, answer)] == [
        ("request", "request_node_info", True),
        ("answer", "request_node_info", True),
    ]


def test_snapshot_wakes_observers_only_for_a_recent_dispatched_rule_request(
    bench: Bench,
) -> None:
    before = read_snapshot(bench.database, bench.clock)
    assert before.rule_sent_at is None

    bench.dispatched(bench.request(Operation.TRACEROUTE))
    assert read_snapshot(bench.database, bench.clock).rule_sent_at is None

    bench.clock.advance(30)
    queued = bench.submit(bench.request(Operation.REQUEST_POSITION))
    with bench.database.session() as session:
        row = session.get(CommandRow, queued.request.id)
        runtime = session.get(RuleRuntimeRow, 1)
        assert row is not None and runtime is not None
        row.rule_id = "fictional-rule"
        runtime.automation_paused = False
    assert read_snapshot(bench.database, bench.clock).rule_sent_at is None

    claimed = bench.claim()
    assert claimed is not None and claimed.dispatch is not None
    assert claimed.request.id == queued.request.id
    with Projector(bench.database) as projector:
        assert projector.run_once() == 1
    events = PostgresObservationRepository(bench.database).read_events(
        before.cursor, frozenset({"observe:read"})
    )
    assert [(event.kind, event.payload) for event in events.events] == [("rules.changed", {})]
    current = read_snapshot(bench.database, bench.clock)
    assert current.cursor == events.cursor
    assert current.rule_sent_at == claimed.dispatch.at
    movement = next(
        item
        for item in read(bench.database, bench.clock.now).movements
        if item.command_id == claimed.request.id
    )
    assert (movement.by_rule, movement.kind, movement.at) == (True, "request", current.rule_sent_at)

    bench.clock.advance(121)
    assert read_snapshot(bench.database, bench.clock).rule_sent_at is None


def test_newer_submissions_do_not_hide_an_indexed_recent_dispatch(bench: Bench) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    assert command.dispatch is not None
    with bench.database.session() as session:
        session.get_one(CommandRow, command.request.id).rule_id = "fictional-rule"
        session.execute(
            text("""INSERT INTO radio_command
                (id, epoch, request_key, fingerprint, actor_id, source_id, network_id,
                 physical_id, target_id, operation, request, state, changed_at, evidence)
                SELECT 'old-' || n, :epoch, 'old-' || n, 'synthetic', 'test', 'radio', 'mesh',
                       '!00000001', '!00000002', 'traceroute', '{}', 'expired', :at, '[]'
                FROM generate_series(1, 100000) AS n"""),
            {"epoch": bench.epoch, "at": bench.clock.now - HOUR},
        )
        session.execute(text("ANALYZE radio_command"))

    statements: list[tuple[str, Any]] = []

    def record(_connection: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        if "FROM radio_command" in statement:
            statements.append((statement, parameters))

    event.listen(bench.database.engine, "before_cursor_execute", record)
    try:
        assert read_snapshot(bench.database, bench.clock).rule_sent_at == command.dispatch.at
    finally:
        event.remove(bench.database.engine, "before_cursor_execute", record)

    ((statement, parameters),) = statements
    with bench.database.session() as session:
        lines = (
            session.connection()
            .exec_driver_sql("EXPLAIN (ANALYZE, TIMING OFF) " + statement, parameters)
            .scalars()
        )
        plan = "\n".join(lines)
    assert "ix_radio_command_dispatch_time" in plan
    page = read(bench.database, bench.clock.now)
    assert not page.truncated and one(page).id == command.request.id


def test_a_request_that_was_not_sent_does_not_move(bench: Bench) -> None:
    bench.submit(bench.request())

    assert read(bench.database, bench.clock.now).movements == ()


def test_a_request_that_may_never_have_left_does_not_move(bench: Bench) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    bench.repository.fail_dispatch(command.request.id, bench.radio(), bench.epoch)
    assert read(bench.database, bench.clock.now).movements == ()

    # A copy at another radio, or a report of attempts without an answer, proves the opposite.
    bench.clock.advance(2)
    store(bench, commands.BROKER, outgoing(bench, command))
    assert one(read(bench.database, bench.clock.now)).id == command.request.id


@pytest.mark.parametrize("settled", ["open", "failed", "no_response"])
def test_transport_only_evidence_does_not_show_a_rule_request(bench: Bench, settled: str) -> None:
    bench.configure(mqtt_command_radio=True)
    radio = bench.radio(selected=True)
    command = bench.dispatched(
        bench.request(
            Operation.TRACEROUTE, radio=radio, mqtt_only=True, observers=(commands.BROKER,)
        )
    )
    with bench.database.session() as session:
        session.get_one(CommandRow, command.request.id).rule_id = "fictional-rule"
    bench.record(command, bench.evidence(command, EvidenceKind.BROKER_ACK))
    bench.record(
        command,
        replace(
            bench.evidence(command, EvidenceKind.BROKER_COPY),
            source_id=commands.BROKER,
            gateway_id=commands.RADIO_NODE,
        ),
    )
    if settled == "failed":
        bench.repository.fail_dispatch(command.request.id, radio, bench.epoch)
    elif settled == "no_response":
        bench.clock.advance(command.request.response_timeout.total_seconds())
        assert bench.settle(command, radio=radio) == 1
    assert read(bench.database, bench.clock.now).movements == ()
    assert read_snapshot(bench.database, bench.clock).rule_sent_at is None


@pytest.mark.parametrize("copy", ["retained", "own", "internet", "before"])
def test_a_copy_must_show_an_air_reception_after_dispatch(bench: Bench, copy: str) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    bench.repository.fail_dispatch(command.request.id, bench.radio(), bench.epoch)
    packet = outgoing(bench, command)
    if copy == "retained":
        packet = replace(packet, ingest_class="retained")
    elif copy == "own":
        packet = replace(packet, gateway_id=RADIO)
    elif copy == "internet":
        packet = replace(packet, via_mqtt=True)
    else:
        packet = replace(packet, received_at=bench.clock.now - seconds(1))
    store(bench, commands.BROKER, packet)
    assert all(item.command_id is None for item in read(bench.database, bench.clock.now).movements)


def test_a_request_that_the_radio_repeated_in_vain_moved(bench: Bench) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    tried = replace(
        bench.evidence(command, EvidenceKind.ROUTING_ERROR),
        error_code="max_retransmit",
        origin_id=commands.RADIO_NODE,
        destination_id=commands.RADIO_NODE,
    )
    bench.clock.advance(1)
    bench.record(command, tried)
    bench.repository.fail_dispatch(command.request.id, bench.radio(), bench.epoch)

    assert bench.repository.get(command.request.id).state == "outcome_unknown"
    assert one(read(bench.database, bench.clock.now)).id == command.request.id


@pytest.mark.parametrize(("refused_by", "shown"), [("own radio", False), ("target", True)])
def test_a_refused_request_moves_only_if_it_left_the_radio(
    bench: Bench, refused_by: str, shown: bool
) -> None:
    command = bench.dispatched(bench.request(Operation.TRACEROUTE))
    error = replace(bench.evidence(command, EvidenceKind.ROUTING_ERROR), error_code="no_channel")
    if refused_by == "own radio":
        error = replace(error, origin_id=commands.RADIO_NODE, destination_id=commands.RADIO_NODE)
    bench.clock.advance(1)
    bench.record(command, error)

    assert [item.id for item in read(bench.database, bench.clock.now).movements] == (
        [command.request.id] if shown else []
    )


# MeshCore


def test_a_packet_without_a_sender_can_still_be_heard_directly(database: Database) -> None:
    repository = meshcore.seed(database)
    message = replace(meshcore.heard(), packet_type="grp_txt", port=5, sender_key=None)
    meshcore.apply(database, repository, meshcore.delivery("one", message, meshcore.COMPANION))

    found = one(read(database, NOW + seconds(5)))
    assert found.sender is None
    assert [(item.direct, item.unknown_hops) for item in found.hearings] == [(True, None)]


def test_a_meshcore_radio_returns_after_six_hours(database: Database) -> None:
    repository = meshcore.seed(database)
    other = replace(meshcore.heard(NOW - 5.5 * HOUR), packet_type="grp_txt", sender_key=None)
    for id, data in (
        ("before", meshcore.advert(NOW - 7 * HOUR, "Fictional", "b")),
        ("between", other),
        ("again", meshcore.advert(NOW - seconds(30), "Fictional", "d")),
    ):
        meshcore.apply(database, repository, meshcore.delivery(id, data, meshcore.COMPANION))

    found = one(read(database, NOW))
    assert (found.kind, found.sender) == ("appeared", meshcore.node(meshcore.SENDER))
    assert found.heard_before == NOW - 7 * HOUR


def test_meshcore_counts_the_repeaters_that_a_flood_collected(database: Database) -> None:
    repository = meshcore.seed(database)
    message = replace(meshcore.heard(), packet_type="grp_txt", port=5)
    relayed = replace(
        meshcore.logged(NOW + seconds(2)),
        packet_type="grp_txt",
        port=5,
        path_refs=("0b0c", "0d0e"),
    )
    for id, data, source in (
        ("companion", message, meshcore.COMPANION),
        ("repeater", relayed, meshcore.REPEATER),
    ):
        meshcore.apply(database, repository, meshcore.delivery(id, data, source))

    found = one(read(database, NOW + seconds(5)))
    assert (found.kind, found.to_everyone) == ("message", True)
    assert found.sender == meshcore.node(meshcore.SENDER)
    assert [(item.receiver, item.direct, item.unknown_hops) for item in found.hearings] == [
        (meshcore.node(meshcore.COMPANION_KEY), True, None),
        (meshcore.node(meshcore.REPEATER_KEY), False, 2),
    ]


# API


def test_the_route_needs_permission_and_never_sends_text_or_a_position(database: Database) -> None:
    mesh = Mesh(database)
    mesh.hear(seconds(5))
    repository = PostgresMovementRepository(database, lambda: NOW)
    with open_harness(database, movement_service=MovementService(repository)) as harness:
        path = "/workspace/movements"
        page = harness.read(path)
        assert set(page) == {"cursor", "movements", "nodes", "truncated"}
        assert set(page["nodes"][0]) == {"id", "name"}
        allowed = {field for field in Movement.__dataclass_fields__}
        assert set(page["movements"][0]) == allowed
        assert not allowed & {"text", "body", "position", "latitude", "longitude", "channel"}
        assert harness.read(path, after=page["cursor"])["movements"] == page["movements"]

        assert harness.get(path, harness.credential("observe:read")).status_code == 200
        expect_problem(
            harness.get(path, harness.credential("radio:command")), 403, "permission_denied"
        )
        assert harness.get(path, after="yesterday").status_code == 422
        assert harness.get(path, limit=5).status_code == 422
