"""Saved endpoints, their limits, and what a restore or an earlier release must not keep."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.command_routing import BROADCAST_ID, CommandError, Operation
from bunnyui.domain.sources import SourceError, mesh_node_id, node_number
from bunnyui.domain.virtual_nodes import (
    MAX_ENDPOINTS,
    ClientSession,
    RefusedRequest,
    VirtualNode,
    VirtualNodeError,
    VirtualNodeSettings,
    VirtualNodeStatus,
    current_status,
)
from bunnyui.ports.virtual_nodes import LiveRadio
from bunnyui.storage import virtual_nodes
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from sqlalchemy import select, text

from backend.tests.commands.test_command_repository import (
    BROKER,
    OTHER_SOURCE,
    RADIO_NODE,
    SOURCE,
    START,
    TARGET_NODE,
    Bench,
    bench,
)
from backend.tests.evidence.support import downgrade
from backend.tests.virtual_node.test_client_commands import app_request

__all__ = ["bench"]
ACTOR = "session:fictional-owner"
NAME = "Fictional endpoint"


@pytest.fixture
def nodes(bench: Bench) -> PostgresVirtualNodeRepository:
    return PostgresVirtualNodeRepository(bench.database, bench.clock)


def settings(**changes: Any) -> VirtualNodeSettings:
    return replace(VirtualNodeSettings(NAME, SOURCE, enabled=True), **changes)


def create(nodes: PostgresVirtualNodeRepository, **changes: Any) -> VirtualNode:
    return nodes.create(settings(**changes), ACTOR, uuid4().hex)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"name": "  "}, "invalid_virtual_node_name"),
        ({"name": "x" * 61}, "invalid_virtual_node_name"),
        ({"port": 80}, "invalid_virtual_node_port"),
        ({"port": True}, "invalid_virtual_node_port"),
        ({"max_sessions": 0}, "invalid_session_limit"),
        ({"max_sessions": 17}, "invalid_session_limit"),
        ({"target_node_id": "12345678"}, "invalid_native_node"),
        ({"lan": 1}, "invalid_request"),
        ({"can_send": 1}, "invalid_request"),
    ],
)
def test_settings_are_bounded(changes: dict[str, Any], code: str) -> None:
    with pytest.raises(VirtualNodeError, match=code):
        settings(**changes)


def test_an_old_status_never_shows_connected_apps() -> None:
    session = ClientSession("one", "192.0.2.7", START, ready=True)
    refusals = (RefusedRequest("reboot_seconds", 2, START),)
    status = VirtualNodeStatus(
        "listening", sessions=(session,), refusals=refusals, observed_at=START
    )
    node = VirtualNode("id", 1, settings(), status=status)
    assert current_status(node, START + timedelta(seconds=30)) == status
    late = current_status(node, START + timedelta(seconds=31))
    assert (late.state, late.sessions, late.refusals) == ("unknown", (), refusals)
    off = current_status(replace(node, settings=settings(enabled=False)), START)
    assert (off.state, off.sessions) == ("off", ())


@pytest.mark.integration
def test_an_exact_retry_creates_one_endpoint(nodes: PostgresVirtualNodeRepository) -> None:
    key = uuid4().hex
    first = nodes.create(settings(), ACTOR, key)
    assert nodes.create(settings(), ACTOR, key) == first
    assert nodes.nodes() == (first,)
    with pytest.raises(VirtualNodeError, match="virtual_node_port_used"):
        create(nodes)
    for number in range(1, MAX_ENDPOINTS):
        create(nodes, port=5000 + number)
    with pytest.raises(VirtualNodeError, match="virtual_node_limit"):
        create(nodes, port=6000)


@pytest.mark.integration
def test_an_endpoint_needs_a_direct_radio_and_another_target(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    for changes, code in (
        ({"source_id": BROKER}, "virtual_node_needs_direct_radio"),
        ({"source_id": "unknown-source"}, "source_not_found"),
        ({"target_node_id": RADIO_NODE.upper().replace("!0A", "!0a")}, "target_is_radio"),
    ):
        with pytest.raises(VirtualNodeError, match=code):
            create(nodes, **changes)
    with bench.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True
    with pytest.raises(VirtualNodeError, match="fixture_source_active"):
        create(nodes)
    create(nodes, enabled=False)
    assert nodes.plan().nodes == ()


@pytest.mark.integration
def test_changes_need_the_present_revision(nodes: PostgresVirtualNodeRepository) -> None:
    node = create(nodes)
    saved = nodes.save(node.id, 1, settings(name="Renamed", port=4500), ACTOR, uuid4().hex)
    assert (saved.revision, saved.settings.name, saved.settings.port) == (2, "Renamed", 4500)
    with pytest.raises(VirtualNodeError, match="revision_conflict"):
        nodes.save(node.id, 1, settings(), ACTOR, uuid4().hex)
    with pytest.raises(VirtualNodeError, match="virtual_node_enabled"):
        nodes.delete(node.id, 2, ACTOR, uuid4().hex)
    nodes.save(node.id, 2, settings(enabled=False), ACTOR, uuid4().hex)
    key = uuid4().hex
    nodes.delete(node.id, 3, ACTOR, key)
    nodes.delete(node.id, 3, ACTOR, key)
    assert nodes.nodes() == ()


def pause(bench: Bench, paused: bool) -> None:
    with bench.database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = paused


@pytest.mark.integration
def test_administration_ends_by_itself_and_with_every_change(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    node = create(nodes)
    epoch = nodes.plan().epoch
    with pytest.raises(VirtualNodeError, match="administration_not_allowed"):
        nodes.authorize_write(node.id, "set_owner", epoch, SOURCE, 1, 1)
    allowed = nodes.set_administration(node.id, 1, True, ACTOR, uuid4().hex)
    nodes.authorize_write(node.id, "set_owner", epoch, SOURCE, 1, 1)
    with pytest.raises(VirtualNodeError, match="administration_not_allowed"):
        nodes.authorize_write(node.id, "set_owner", str(uuid4()), SOURCE, 1, 1)
    pause(bench, True)
    with pytest.raises(VirtualNodeError, match="transmissions_paused"):
        nodes.authorize_write(node.id, "set_owner", epoch, SOURCE, 1, 1)
    pause(bench, False)
    assert allowed.administration(bench.clock.now + timedelta(minutes=59))
    bench.clock.advance(3600)
    with pytest.raises(VirtualNodeError, match="administration_not_allowed"):
        nodes.authorize_write(node.id, "set_owner", epoch, SOURCE, 1, 1)
    again = nodes.set_administration(node.id, allowed.revision, True, ACTOR, uuid4().hex)
    saved = nodes.save(node.id, again.revision, settings(lan=True), ACTOR, uuid4().hex)
    assert saved.administration_until is None
    with bench.database.session() as session:
        writes = session.execute(
            select(AuditRow.actor_id, AuditRow.result).where(
                AuditRow.action == "virtual_node.write"
            )
        ).all()
    assert [tuple(item) for item in writes] == [(f"virtual-node:{node.id}", "set_owner")]


@pytest.mark.integration
def test_a_grant_for_another_radio_never_authorizes_an_old_request(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    node = create(nodes)
    saved = nodes.save(node.id, 1, settings(source_id=OTHER_SOURCE), ACTOR, uuid4().hex)
    nodes.set_administration(node.id, saved.revision, True, ACTOR, uuid4().hex)
    for source, generation, revision in (
        (SOURCE, 1, 1),
        (OTHER_SOURCE, 2, 1),
        (OTHER_SOURCE, 1, 2),
    ):
        with pytest.raises(VirtualNodeError, match="administration_not_allowed"):
            nodes.authorize_write(node.id, "set_owner", bench.epoch, source, generation, revision)
    bench.configure(OTHER_SOURCE, enabled=False)
    with pytest.raises(VirtualNodeError, match="administration_not_allowed"):
        nodes.authorize_write(node.id, "set_owner", bench.epoch, OTHER_SOURCE, 1, 1)
    with bench.database.session() as session:
        assert (
            session.scalar(select(AuditRow.id).where(AuditRow.action == "virtual_node.write"))
            is None
        )


@pytest.mark.integration
def test_a_change_of_radio_validates_bound_targets_and_ends_administration(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    node = create(nodes)
    allowed = nodes.set_administration(node.id, 1, True, ACTOR, uuid4().hex)
    create(nodes, port=4500, target_node_id=TARGET_NODE)
    sources = PostgresSourceRepository(bench.database)
    initial = next(item.settings for item in sources.direct_sources() if item.id == SOURCE)
    changed = replace(initial, expected_node_id=TARGET_NODE, endpoint="new.example")
    with pytest.raises(SourceError, match="target_is_radio"):
        sources.save_direct_source(changed, ACTOR, SOURCE, 1, uuid4().hex)
    assert nodes.node(node.id) == allowed
    sources.save_direct_source(
        replace(changed, expected_node_id="!0a001122"), ACTOR, SOURCE, 1, uuid4().hex
    )
    saved = nodes.node(node.id)
    assert saved.administration_until is None and saved.revision > allowed.revision


@pytest.mark.integration
def test_administration_needs_an_enabled_endpoint_of_the_radio_itself(
    nodes: PostgresVirtualNodeRepository,
) -> None:
    off = create(nodes, enabled=False)
    with pytest.raises(VirtualNodeError, match="virtual_node_disabled"):
        nodes.set_administration(off.id, 1, True, ACTOR, uuid4().hex)
    routed = create(nodes, port=4500, target_node_id=TARGET_NODE)
    with pytest.raises(VirtualNodeError, match="remote_administration_unproven"):
        nodes.set_administration(routed.id, 1, True, ACTOR, uuid4().hex)
    # An app that cannot send must not change the radio either.
    silent = create(nodes, port=4501, can_send=False)
    with pytest.raises(VirtualNodeError, match="app_sending_off"):
        nodes.set_administration(silent.id, 1, True, ACTOR, uuid4().hex)
    nodes.set_administration(silent.id, 1, False, ACTOR, uuid4().hex)


@pytest.mark.integration
def test_a_restore_ends_administration(bench: Bench, nodes: PostgresVirtualNodeRepository) -> None:
    node = create(nodes)
    nodes.set_administration(node.id, 1, True, ACTOR, uuid4().hex)
    with Projector(bench.database) as projector:
        projector.reset_epoch()
    restored = nodes.node(node.id)
    assert restored.administration_until is None and restored.settings.enabled


@pytest.mark.integration
def test_a_report_replaces_the_last_one(nodes: PostgresVirtualNodeRepository) -> None:
    node = create(nodes)
    session = ClientSession("one", "192.0.2.7", START, ready=True)
    status = VirtualNodeStatus(
        "listening",
        addresses=("127.0.0.1:4403",),
        radio_ready=True,
        snapshot_at=START,
        sessions=(session,),
        refusals=(RefusedRequest("waypoint", 1, START),),
        observed_at=START,
    )
    nodes.report({node.id: status, "removed-endpoint": status}, START)
    assert nodes.node(node.id).status == status
    nodes.report({node.id: replace(status, sessions=())}, START)
    assert nodes.node(node.id).status.sessions == ()


@pytest.mark.integration
def test_a_report_never_deadlocks_with_a_change_of_its_radio(
    bench: Bench, nodes: PostgresVirtualNodeRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = sorted((create(nodes), create(nodes, port=4500)), key=lambda node: node.id)
    # A new port also writes a new index entry, so every scan now finds the first row last.
    nodes.save(first.id, 1, replace(first.settings, port=4600), ACTOR, uuid4().hex)
    sources = PostgresSourceRepository(bench.database)
    initial = next(item.settings for item in sources.direct_sources() if item.id == SOURCE)
    changed = replace(initial, expected_node_id="!0a001122", endpoint="new.example")
    locked, proceed = Event(), Event()
    payload = virtual_nodes._payload  # pyright: ignore[reportPrivateUsage]

    def pause(status: VirtualNodeStatus) -> dict[str, Any]:
        locked.set()
        assert proceed.wait(10)
        return payload(status)

    monkeypatch.setattr(virtual_nodes, "_payload", pause)
    status = VirtualNodeStatus("listening", observed_at=START)
    with ThreadPoolExecutor(2) as pool:
        reporting = pool.submit(nodes.report, {first.id: status, second.id: status}, START)
        try:
            assert locked.wait(10)
            saving = pool.submit(sources.save_direct_source, changed, ACTOR, SOURCE, 1, uuid4().hex)
            with pytest.raises(TimeoutError):
                saving.result(timeout=1)
        finally:
            proceed.set()
        reporting.result(timeout=10)
        assert saving.result(timeout=10).revision == 2


@pytest.mark.integration
def test_an_endpoint_that_no_longer_runs_keeps_only_its_counts(
    nodes: PostgresVirtualNodeRepository,
) -> None:
    node = create(nodes)
    refusals = (RefusedRequest("waypoint", 1, START),)
    status = VirtualNodeStatus(
        "listening",
        addresses=("127.0.0.1:4403",),
        radio_ready=True,
        sessions=(ClientSession("one", "192.0.2.7", START, ready=True),),
        refusals=refusals,
        observed_at=START,
    )
    nodes.report({node.id: status}, START)
    nodes.report({}, START)
    ended = nodes.node(node.id).status
    assert (ended.state, ended.addresses, ended.sessions) == ("off", (), ())
    assert ended.refusals == refusals


@pytest.mark.integration
def test_a_route_comes_from_the_live_radio_and_known_nodes(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    node = create(nodes)
    live = LiveRadio(SOURCE, 1, 3)
    number = node_number(TARGET_NODE)
    radio, target = nodes.route(node.id, live, Operation.DIRECT_TEXT, number)
    assert (radio.physical_id, radio.generation, target.native_id) == (RADIO_NODE, 1, TARGET_NODE)
    _, channel = nodes.route(node.id, live, Operation.CHANNEL_TEXT, 0xFFFFFFFF)
    assert channel.native_id == BROADCAST_ID and channel.broadcast
    with pytest.raises(CommandError, match="command_target_not_found"):
        nodes.route(node.id, live, Operation.TRACEROUTE, 0x7777)
    with pytest.raises(CommandError, match="virtual_node_disabled"):
        nodes.route(node.id, replace(live, source_id="other"), Operation.TRACEROUTE, number)
    with bench.database.session() as session:
        row = session.get(NodeIdentityRow, mesh_node_id(radio.network_id, number))
        assert row is not None
        row.identity_state = "conflicted"
    with pytest.raises(CommandError, match="identity_conflict"):
        nodes.route(node.id, live, Operation.DIRECT_TEXT, number)
    nodes.route(node.id, live, Operation.TRACEROUTE, number)
    routed = create(nodes, name="Routed", port=4404, target_node_id=TARGET_NODE)
    nodes.route(routed.id, live, Operation.TRACEROUTE, number)
    for operation, other in ((Operation.CHANNEL_TEXT, 0xFFFFFFFF), (Operation.TRACEROUTE, 9)):
        with pytest.raises(CommandError, match="other_target"):
            nodes.route(routed.id, live, operation, other)


@pytest.mark.integration
def test_an_app_that_may_only_read_sends_nothing(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    node, live = create(nodes, can_send=False), LiveRadio(SOURCE, 1, 3)
    assert nodes.node(node.id).settings.can_send is False
    number = node_number(TARGET_NODE)
    for operation, target in (
        (Operation.CHANNEL_TEXT, 0xFFFFFFFF),
        (Operation.DIRECT_TEXT, number),
        (Operation.TRACEROUTE, number),
    ):
        with pytest.raises(CommandError, match="app_sending_off"):
            nodes.route(node.id, live, operation, target)
    # An earlier release would let the app send.
    with pytest.raises(RuntimeError, match="must not send prevents"):
        downgrade(bench.database, "20261226_22")
    nodes.save(node.id, 1, settings(), ACTOR, uuid4().hex)
    downgrade(bench.database, "20261226_22")
    migrate(bench.database)
    assert nodes.node(node.id).settings.can_send is True
    nodes.route(node.id, live, Operation.DIRECT_TEXT, number)


@pytest.mark.integration
def test_the_downgrade_never_loses_an_endpoint_or_misreads_a_command(
    bench: Bench, nodes: PostgresVirtualNodeRepository
) -> None:
    manual = bench.submit(bench.request())
    node = create(nodes, enabled=False)
    with pytest.raises(RuntimeError, match="saved virtual nodes prevent"):
        downgrade(bench.database, "20261224_16")
    nodes.delete(node.id, 1, ACTOR, uuid4().hex)
    bench.submit(app_request(bench, 5001, Operation.TRACEROUTE))
    with pytest.raises(RuntimeError, match="stored app commands prevent"):
        downgrade(bench.database, "20261224_16")
    with bench.database.session() as session:
        session.execute(text("DELETE FROM radio_command WHERE request -> 'client' <> 'null'"))
    downgrade(bench.database, "20261224_16")
    migrate(bench.database)
    assert bench.database.schema_ready()
    assert bench.repository.get(manual.request.id) == manual
