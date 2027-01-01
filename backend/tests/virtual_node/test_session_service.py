"""Apps, sessions, and message routing, with a scripted source process and no database."""

import asyncio
import socket
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.virtual_nodes import VirtualNode, VirtualNodeSettings
from bunnyui.ports.virtual_nodes import ReplayPacket, SessionPlan, SessionSource
from bunnyui.runtime import virtual_node_server, virtual_node_sessions
from bunnyui.runtime.virtual_node_link import (
    Hello,
    LinkMessage,
    Outcome,
    Received,
    Request,
    Sent,
    Serve,
    Snapshot,
    encode,
    read_message,
    socket_path,
)
from bunnyui.runtime.virtual_node_server import MAX_MESSAGES, MAX_PENDING, VirtualNodeServer
from bunnyui_meshtastic.client_messages import queue_status, routing_result
from bunnyui_meshtastic.client_snapshot import ClientSnapshot
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic_direct.framing import frame

from .app_client import App, eventually
from .test_client_snapshot import SECRETS, capture, owned_handshake

ERROR = mesh_pb2.Routing
SOURCE = "owned-direct-source"
# The other node of the owned handshake.
PEER = 0x23456789
OTHER = 0x55667788


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def node(port: int, name: str = "one", **changes: object) -> VirtualNode:
    settings = VirtualNodeSettings(name, SOURCE, port, enabled=True)
    return VirtualNode(name, 1, replace(settings, **changes))  # type: ignore[arg-type]


def direct(own: int, to: int, body: str, packet_id: int) -> Sent:
    """A direct message that an app sent through the radio."""
    return Sent(
        packet_id,
        packet(portnums_pb2.TEXT_MESSAGE_APP, body.encode(), packet_id, own, to),
    )


def packet(
    port: portnums_pb2.PortNum,
    payload: bytes,
    packet_id: int,
    sender: int = PEER,
    to: int = 0xFFFFFFFF,
    request_id: int = 0,
) -> bytes:
    result = mesh_pb2.FromRadio()
    setattr(result.packet, "from", sender)
    result.packet.id, result.packet.to = packet_id, to
    result.packet.rx_time = int(utc_now().timestamp())
    result.packet.decoded.portnum = port
    result.packet.decoded.payload = payload
    result.packet.decoded.request_id = request_id
    return result.SerializeToString()


def text(body: str, packet_id: int, sender: int = PEER) -> bytes:
    return packet(portnums_pb2.TEXT_MESSAGE_APP, body.encode(), packet_id, sender)


class Source:
    """The other end of the private link, driven by each test."""

    def __init__(self, snapshot: ClientSnapshot) -> None:
        self.snapshot, self.own = snapshot, snapshot.own_node
        self.requests: list[Request] = []
        self.serving = False

    async def connect(
        self,
        path: Path,
        generation: int = 1,
        epoch: str = "epoch-one",
        own: int | None = None,
        network_id: str = "fictional-network",
    ) -> None:
        reader, self.writer = await asyncio.open_unix_connection(str(path))
        self.reading = asyncio.create_task(self._read(reader))
        await self.send(Hello(SOURCE, own or self.own, generation, epoch, network_id))

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while (message := await read_message(reader)) is not None:
            if isinstance(message, Serve):
                self.serving = message.enabled
            elif isinstance(message, Request):
                self.requests.append(message)
        self.serving = False

    async def send(self, message: LinkMessage) -> None:
        self.writer.write(encode(message))
        await self.writer.drain()

    async def ready(self) -> None:
        await self.send(Snapshot.of(self.snapshot))

    async def radio(self, body: bytes, cached: int | None = None) -> None:
        await self.send(Received(body, cached))

    async def disconnect(self) -> None:
        self.writer.close()
        await self.reading


class Bench:
    def __init__(self, server: VirtualNodeServer, source: Source, path: Path) -> None:
        self.server, self.source, self.path = server, source, path

    async def use(
        self,
        *nodes: VirtualNode,
        epoch: str = "epoch-one",
        deleted: frozenset[ReplayPacket] = frozenset(),
        sources: tuple[SessionSource, ...] | None = None,
    ) -> None:
        await self.server.apply(SessionPlan(epoch, nodes, deleted=deleted, sources=sources))

    async def start(self, *nodes: VirtualNode) -> None:
        await self.use(*nodes)
        await self.source.connect(self.path)
        await self.source.ready()
        await eventually(lambda: all(s.radio_ready for s in self.server.statuses().values()))


@asynccontextmanager
async def bench(
    clock: Callable[[], datetime] = utc_now,
    away_seconds: float = 0.0,
    check_replay: Callable[[tuple[ReplayPacket, ...]], Awaitable[SessionPlan | None]] | None = None,
    **addresses: Any,
) -> AsyncGenerator[Bench]:
    with TemporaryDirectory(prefix="bunny-") as directory:
        path = socket_path(Path(directory))
        server = VirtualNodeServer(path, clock=clock, away_seconds=away_seconds, **addresses)
        await server.start(check_replay)
        source = Source(capture(owned_handshake()))
        try:
            yield Bench(server, source, path)
        finally:
            if hasattr(source, "writer"):
                source.writer.close()
            await server.close()


def test_an_app_sees_nodes_and_channels_and_no_secret() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                assert {b.source.own, PEER} <= app.nodes()
                assert any(item.HasField("channel") for item in app.received)
                await app.write(mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat()))
                await eventually(lambda: app.received[-1].HasField("queueStatus"))
                raw = b"".join(item.SerializeToString() for item in app.received)
                assert not [secret for secret in SECRETS if secret in raw]
                assert b.source.requests == []

    asyncio.run(scenario())


def test_two_apps_see_each_message_exactly_once_and_only_the_sender_gets_results() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as first, App(port) as second:
                await first.handshake()
                await second.handshake()
                await first.text("from first", 71)
                await eventually(lambda: len(b.source.requests) == 1)
                request = b.source.requests[0]
                await b.source.send(Outcome(request.token, "sent"))
                await b.source.send(Sent(71, text("from first", 71, b.source.own)))
                await b.source.radio(queue_status(15, 16, 71))
                await b.source.radio(routing_result(b.source.own, 900, 71, ERROR.MAX_RETRANSMIT))
                await b.source.radio(text("from the mesh", 72))
                await eventually(lambda: "from the mesh" in second.texts())
                await eventually(lambda: "from the mesh" in first.texts())
                assert second.texts() == ["from first", "from the mesh"]
                assert first.texts() == ["from the mesh"]
                assert first.queued(71) and first.results(71) == [ERROR.MAX_RETRANSMIT]
                assert not second.queued(71) and second.results(71) == []
            # An app that connects later sees both once, with their original IDs.
            async with App(port) as third:
                await third.handshake()
                await eventually(lambda: len(third.texts()) == 2)
                await b.source.radio(text("latest", 73))
                await eventually(lambda: "latest" in third.texts())
                assert third.texts() == ["from first", "from the mesh", "latest"]

    asyncio.run(scenario())


def test_a_repeated_packet_id_is_never_passed_on_twice() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                await app.text("once", 81)
                await app.text("once", 81)
                await eventually(lambda: app.queued(81))
                assert len(b.source.requests) == 1
                # A refused message never left, so the same ID may be used again.
                await b.source.send(
                    Outcome(b.source.requests[0].token, "refused", "client_queue_full")
                )
                await eventually(lambda: app.results(81) == [ERROR.RATE_LIMIT_EXCEEDED])
                await app.text("once", 81)
                await eventually(lambda: len(b.source.requests) == 2)
                # Storage knows IDs that this process forgot. The app is told nothing more.
                await b.source.send(
                    Outcome(b.source.requests[1].token, "refused", "duplicate_packet_id")
                )
                await app.text("next", 82, to=PEER)
                await eventually(lambda: len(b.source.requests) == 3)
                assert len(app.results(81)) == 1
                assert mesh_pb2.ToRadio.FromString(b.source.requests[2].body).packet.to == PEER

    asyncio.run(scenario())


def test_an_app_that_leaves_the_id_open_gets_a_chosen_one() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                await app.text("no id", 0)
                await eventually(lambda: len(b.source.requests) == 1)
                sent = mesh_pb2.ToRadio.FromString(b.source.requests[0].body).packet
                assert sent.id != 0 and sent.decoded.payload == b"no id"

    asyncio.run(scenario())


def test_a_lost_radio_keeps_apps_connected_and_refuses_new_messages() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                await app.text("undecided", 91)
                await eventually(lambda: len(b.source.requests) == 1)
                await b.source.disconnect()
                await eventually(lambda: any("cannot tell" in item for item in app.notices()))
                assert app.results(91) == []
                b.server.tick()
                await eventually(lambda: any("lost its connection" in n for n in app.notices()))
                b.server.tick()
                await app.text("too early", 92)
                await eventually(lambda: app.results(92) == [ERROR.NO_INTERFACE])
                async with App(port) as late:
                    await late.handshake()
                    await eventually(lambda: any("last data" in n for n in late.notices()))
                    assert PEER in late.nodes()
                replacement = Source(b.source.snapshot)
                await replacement.connect(b.path, generation=2)
                await app.text("still too early", 93)
                await eventually(lambda: app.results(93) == [ERROR.NO_INTERFACE])
                await replacement.ready()
                await eventually(lambda: any("again" in n for n in app.notices()[-1:]))
                await replacement.radio(text("after the outage", 94))
                await eventually(lambda: "after the outage" in app.texts())
                assert replacement.requests == [] and not app.closed
                assert sum("lost its connection" in n for n in app.notices()) == 1
                await app.text("now", 95)
                await eventually(lambda: len(replacement.requests) == 1)
                await replacement.disconnect()

    asyncio.run(scenario())


def test_a_later_app_on_the_same_address_does_not_receive_an_old_answer() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                await app.text("then asleep", 101)
                await eventually(lambda: len(b.source.requests) == 1)
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
            await eventually(lambda: not b.server.statuses()["one"].sessions)
            await b.source.radio(routing_result(b.source.own, 901, 101, 0))
            await asyncio.sleep(0.05)
            async with App(port) as app:
                await app.handshake()
                await b.source.radio(text("new traffic", 903))
                await eventually(lambda: "new traffic" in app.texts())
                assert app.results(101) == []

    asyncio.run(scenario())


def test_a_paced_send_reaches_other_apps_without_its_routing_result() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                await app.text("waiting", 102)
                await eventually(lambda: len(b.source.requests) == 1)
            await eventually(lambda: not b.server.statuses()["one"].sessions)
            async with App(port) as successor:
                await successor.handshake()
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
                await b.source.send(direct(b.source.own, 0xFFFFFFFF, "waiting", 102))
                await b.source.radio(routing_result(b.source.own, 902, 102, 0))
                await b.source.radio(text("new traffic", 904))
                await eventually(lambda: "new traffic" in successor.texts())
                assert successor.texts() == ["waiting", "new traffic"]
                assert successor.results(102) == []

    asyncio.run(scenario())


def test_a_source_moved_to_another_mesh_does_not_replay_old_messages() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            endpoint = node(port)
            await b.start(endpoint)
            async with App(port) as app:
                await app.handshake()
                await b.source.radio(text("old mesh", 915))
                await eventually(lambda: "old mesh" in app.texts())
                await b.use(
                    endpoint,
                    sources=(SessionSource(SOURCE, "another-mesh", f"!{b.source.own:08x}"),),
                )
                await eventually(lambda: app.closed)
                assert not b.server.cached() and not b.server.statuses()["one"].radio_ready
                replacement = Source(b.source.snapshot)
                await replacement.connect(b.path, generation=2, network_id="another-mesh")
                try:
                    await eventually(lambda: app.closed)
                    await replacement.ready()
                    await eventually(lambda: b.server.statuses()["one"].radio_ready)
                    async with App(port) as current:
                        await current.handshake()
                        await replacement.radio(text("new mesh", 916))
                        await eventually(lambda: "new mesh" in current.texts())
                        assert current.texts() == ["new mesh"]
                finally:
                    await replacement.disconnect()

    asyncio.run(scenario())


def test_configuration_writes_are_refused_and_counted_without_content() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                message = admin_pb2.AdminMessage()
                message.set_owner.long_name = "Fictional New Name"
                await app.admin(message, 111, b.source.own)
                await app.admin(message, 112, b.source.own)
                await eventually(lambda: app.results(112) == [ERROR.NOT_AUTHORIZED])
                assert app.results(111) == [ERROR.NOT_AUTHORIZED]
                assert sum("settings" in item for item in app.notices()) == 1
                status = b.server.statuses()["one"]
                assert [(item.kind, item.count) for item in status.refusals] == [("set_owner", 2)]
                assert "Fictional" not in repr(status) and b.source.requests == []

    asyncio.run(scenario())


def test_an_endpoint_for_one_remote_node_names_both_radios_and_refuses_the_rest() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port, target_node_id=f"!{PEER:08x}"))
            await b.source.radio(text("from another node", 120, OTHER))
            async with App(port) as app:
                await app.handshake()
                assert app.nodes() == {b.source.own, PEER}
                await eventually(lambda: any("by radio" in item for item in app.notices()))
                await app.request(portnums_pb2.POSITION_APP, 121, PEER)
                await eventually(lambda: len(b.source.requests) == 1)
                await app.text("to everybody", 122)
                await app.request(portnums_pb2.TRACEROUTE_APP, 123, OTHER)
                await eventually(lambda: app.results(123) == [ERROR.NOT_AUTHORIZED])
                assert app.results(122) == [ERROR.NOT_AUTHORIZED]
                rename = admin_pb2.AdminMessage()
                rename.set_owner.long_name = "Fictional New Name"
                await app.admin(rename, 126, b.source.own)
                await eventually(lambda: app.results(126) == [ERROR.NOT_AUTHORIZED])
                await eventually(lambda: any("never changes" in item for item in app.notices()))
                assert not any("administrator" in item for item in app.notices())
                await b.source.radio(text("from another node", 124, OTHER))
                await b.source.radio(
                    packet(
                        portnums_pb2.TEXT_MESSAGE_APP, b"from the target", 125, PEER, b.source.own
                    )
                )
                await eventually(lambda: bool(app.texts()))
                assert app.texts() == ["from the target"] and len(b.source.requests) == 1
            # The explanation is a dialog on one app, so a reconnection does not repeat it.
            async with App(port) as app:
                await app.handshake()
                await eventually(lambda: bool(app.texts()))
                assert app.notices() == []

    asyncio.run(scenario())


def test_an_endpoint_for_one_remote_node_hides_what_other_apps_send_elsewhere() -> None:
    async def scenario() -> None:
        async with bench() as b:
            whole, limited = free_port(), free_port()
            target = f"!{PEER:08x}"
            await b.start(node(whole), node(limited, "two", target_node_id=target))
            own = b.source.own
            async with App(whole) as other, App(limited) as app:
                await other.handshake()
                await app.handshake()
                await b.source.send(direct(own, OTHER, "private to another node", 1201))
                await b.source.send(direct(own, 0xFFFFFFFF, "from the gateway", 1203))
                await b.source.radio(text("broadcast from target", 1204))
                await b.source.radio(
                    packet(portnums_pb2.TEXT_MESSAGE_APP, b"private", 1205, PEER, OTHER)
                )
                await b.source.radio(packet(portnums_pb2.ALERT_APP, b"alert", 1206))
                await b.source.radio(packet(portnums_pb2.TELEMETRY_APP, b"", 1207, PEER, OTHER))
                await b.source.radio(packet(portnums_pb2.TELEMETRY_APP, b"", 1208))
                await b.source.send(direct(own, PEER, "to the target", 1202))
                await eventually(lambda: len(other.texts()) == 5)
                await eventually(lambda: app.texts() == ["to the target"])
                assert {m.packet.id for m in app.received if m.HasField("packet")} == {1208, 1202}
            async with App(limited) as later:
                await later.handshake()
                await eventually(lambda: later.texts() == ["to the target"])
                await asyncio.sleep(0.05)
                assert later.texts() == ["to the target"]

    asyncio.run(scenario())


def test_a_second_app_on_the_same_address_never_takes_the_place_of_the_first() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as second:
                async with App(port) as first:
                    await first.handshake()
                    await second.handshake()
                    await first.text("from the first", 1211)
                    await eventually(lambda: len(b.source.requests) == 1)
                await eventually(lambda: len(b.server.statuses()["one"].sessions) == 1)
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
                await b.source.send(Sent(1211, text("from the first", 1211, sender=b.source.own)))
                await b.source.radio(routing_result(b.source.own, 1212, 1211, 0))
                await eventually(lambda: second.texts() == ["from the first"])
                await asyncio.sleep(0.05)
                assert second.results(1211) == []
                async with App(port) as returned:
                    await returned.handshake()
                    await eventually(lambda: returned.texts() == ["from the first"])
                    assert returned.results(1211) == []
                assert second.results(1211) == []

    asyncio.run(scenario())


def test_an_answer_that_could_belong_to_two_apps_reaches_neither() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as first, App(port) as second:
                await first.handshake()
                await second.handshake()
                await first.text("from the first", 1221)
                await eventually(lambda: len(b.source.requests) == 1)
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
            await eventually(lambda: not b.server.statuses()["one"].sessions)
            async with App(port) as first:
                await first.handshake()
                async with App(port) as second:
                    await second.handshake()
                    await b.source.radio(routing_result(b.source.own, 1222, 1221, 0))
                    await asyncio.sleep(0.05)
                    assert first.results(1221) == second.results(1221) == []
            await eventually(lambda: not b.server.statuses()["one"].sessions)
            # A later connection alone is not a better guess.
            async with App(port) as again:
                await again.handshake()
                await asyncio.sleep(0.05)
                assert again.results(1221) == []

    asyncio.run(scenario())


def test_a_late_answer_stays_private_after_overlapping_reconnections() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                # The phone returns before BunnyUI notices that the first connection is gone.
                async with App(port) as early:
                    await early.handshake()
                    await app.text("then away", 1231)
                    await eventually(lambda: len(b.source.requests) == 1)
                    await b.source.send(Outcome(b.source.requests[0].token, "sent"))
                    await app.__aexit__()
                    await eventually(lambda: len(b.server.statuses()["one"].sessions) == 1)
                    await b.source.radio(routing_result(b.source.own, 1232, 1231, 0))
                    await asyncio.sleep(0.05)
                    assert early.results(1231) == []
                    async with App(port) as later:
                        await later.handshake()
                        await b.source.radio(text("new traffic", 1233))
                        await eventually(lambda: "new traffic" in later.texts())
                        assert later.results(1231) == []
                    assert early.results(1231) == []

    asyncio.run(scenario())


def test_a_radio_notification_about_an_unknown_packet_reaches_nobody() -> None:
    async def scenario() -> None:
        async with bench() as b:
            whole, limited = free_port(), free_port()
            await b.start(node(whole), node(limited, "two", target_node_id=f"!{PEER:08x}"))
            async with App(whole) as first, App(limited) as second:
                await first.handshake()
                await second.handshake()
                for reply_id, message in ((1241, "about a packet"), (0, "about the radio")):
                    value = mesh_pb2.FromRadio()
                    value.clientNotification.message = message
                    if reply_id:
                        value.clientNotification.reply_id = reply_id
                    await b.source.radio(value.SerializeToString())
                for app in (first, second):
                    await eventually(lambda app=app: "about the radio" in app.notices())
                    assert "about a packet" not in app.notices()

    asyncio.run(scenario())


def test_one_app_cannot_fill_the_queue_that_all_apps_of_a_radio_share() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port, other = free_port(), free_port()
            await b.start(node(port), node(other, "two"))
            async with App(port) as busy, App(other) as quiet:
                await busy.handshake()
                await quiet.handshake()
                for number in range(MAX_PENDING + 5):
                    await busy.text("again", 1300 + number)
                last = 1300 + MAX_PENDING + 4
                await eventually(lambda: busy.results(last) == [ERROR.RATE_LIMIT_EXCEEDED])
                assert len(b.source.requests) == MAX_PENDING
                await quiet.text("one message", 1400)
                await eventually(lambda: len(b.source.requests) == MAX_PENDING + 1)

    asyncio.run(scenario())


def test_a_target_that_stays_silent_gets_no_invented_answer() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port, target_node_id=f"!{PEER:08x}"))
            async with App(port) as app:
                await app.handshake()
                await app.request(portnums_pb2.POSITION_APP, 131, PEER)
                await eventually(lambda: len(b.source.requests) == 1)
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
                await b.source.radio(queue_status(15, 16, 131))
                await eventually(lambda: app.queued(131))
                assert app.results(131) == []
                # The gateway radio gave up. That is its own report, and the app sees it.
                await b.source.radio(routing_result(b.source.own, 902, 131, ERROR.MAX_RETRANSMIT))
                await eventually(lambda: app.results(131) == [ERROR.MAX_RETRANSMIT])
                # The target returns, and the same connection works without a change.
                await app.request(portnums_pb2.POSITION_APP, 132, PEER)
                await eventually(lambda: len(b.source.requests) == 2)
                await b.source.send(Outcome(b.source.requests[1].token, "sent"))
                await b.source.radio(
                    packet(portnums_pb2.POSITION_APP, b"", 903, to=b.source.own, request_id=132)
                )
                await eventually(
                    lambda: any(i.packet.decoded.request_id == 132 for i in app.received)
                )

    asyncio.run(scenario())


def test_answers_to_unknown_requests_and_private_kinds_reach_nobody() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                before = len(app.received)
                await b.source.radio(routing_result(b.source.own, 904, 7777, 0))
                await b.source.radio(
                    packet(portnums_pb2.TRACEROUTE_APP, b"", 905, to=b.source.own, request_id=7778)
                )
                await b.source.radio(queue_status(16, 16, 0))
                await b.source.radio(text("last", 906))
                await eventually(lambda: app.texts() == ["last"])
                assert len(app.received) == before + 1

    asyncio.run(scenario())


def test_only_the_expected_diagnostic_reply_goes_to_the_app_that_requested_it() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as origin, App(port) as observer:
                await origin.handshake()
                await observer.handshake()
                await origin.request(portnums_pb2.POSITION_APP, 133, PEER)
                await eventually(lambda: len(b.source.requests) == 1)
                for sender, packet_id, request_id in (
                    (OTHER, 910, 133),
                    (PEER, 911, 133),
                    (PEER, 912, 999),
                ):
                    await b.source.radio(
                        packet(
                            portnums_pb2.POSITION_APP,
                            b"",
                            packet_id,
                            sender=sender,
                            to=b.source.own,
                            request_id=request_id,
                        )
                    )
                await b.source.radio(text("last", 913))
                await eventually(lambda: origin.texts() == observer.texts() == ["last"])
                assert [
                    item.packet.id for item in origin.received if 910 <= item.packet.id <= 912
                ] == [911, 912]
                assert [
                    item.packet.id for item in observer.received if 910 <= item.packet.id <= 912
                ] == [912]

    asyncio.run(scenario())


def test_a_neighbor_report_goes_only_to_the_app_that_requested_it() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as origin, App(port) as observer:
                await origin.handshake()
                await observer.handshake()
                await origin.request(portnums_pb2.NEIGHBORINFO_APP, 134, PEER)
                await eventually(lambda: len(b.source.requests) == 1)
                answer = packet(
                    portnums_pb2.NEIGHBORINFO_APP, b"", 920, to=b.source.own, request_id=134
                )
                await b.source.radio(answer)
                await b.source.radio(text("last", 921))
                await eventually(lambda: origin.texts() == observer.texts() == ["last"])
                assert 920 in [item.packet.id for item in origin.received]
                assert 920 not in [item.packet.id for item in observer.received]

    asyncio.run(scenario())


def test_a_message_that_a_broker_returns_is_not_shown_again() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as first, App(port) as second:
                await first.handshake()
                await second.handshake()
                await first.text("from first", 71)
                await eventually(lambda: len(b.source.requests) == 1)
                await b.source.send(Outcome(b.source.requests[0].token, "sent"))
                own = text("from first", 71, b.source.own)
                await b.source.send(Sent(71, own))
                await b.source.radio(own)
                # Another radio can use the same number for its own message.
                await b.source.radio(text("from the mesh", 71))
                await eventually(lambda: "from the mesh" in first.texts())
                await eventually(lambda: "from the mesh" in second.texts())
                assert first.texts() == ["from the mesh"]
                assert second.texts() == ["from first", "from the mesh"]
            async with App(port) as third:
                await third.handshake()
                await eventually(lambda: third.texts() == ["from first", "from the mesh"])

    asyncio.run(scenario())


def test_an_unread_radio_and_a_full_endpoint_close_the_connection() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.use(node(port, max_sessions=1))
            async with App(port) as app:
                await app.write(mesh_pb2.ToRadio(want_config_id=5))
                await eventually(lambda: app.closed)
                assert app.received == []
            await b.source.connect(b.path)
            await b.source.ready()
            await eventually(lambda: b.server.statuses()["one"].radio_ready)
            async with App(port) as first:
                await first.handshake()
                async with App(port) as second:
                    await eventually(lambda: second.closed)
                assert not first.closed
                kinds = [item.kind for item in b.server.statuses()["one"].refusals]
                assert kinds == ["too_many_sessions"]

    asyncio.run(scenario())


def test_unreadable_frames_end_only_their_own_session() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as good, App(port) as bad:
                await good.handshake()
                for _ in range(virtual_node_sessions.MAX_REFUSED_FRAMES):
                    bad.writer.write(b"\x94\xc3\x00\x02\x0a\xff")
                await eventually(lambda: bad.closed)
                await b.source.radio(text("still here", 140))
                await eventually(lambda: good.texts() == ["still here"])

    asyncio.run(scenario())


def test_an_app_that_stops_reading_is_disconnected_without_delaying_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(virtual_node_sessions, "MAX_WAITING", 40)
    monkeypatch.setattr(virtual_node_sessions, "MAX_OPTIONAL", 20)

    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            stalled = socket.socket()
            stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            stalled.setblocking(False)
            loop = asyncio.get_running_loop()
            await loop.sock_connect(stalled, ("127.0.0.1", port))
            hello = App(port)
            hello.writer = (await asyncio.open_connection(sock=stalled))[1]
            stalled_transport = hello.writer.transport
            assert isinstance(stalled_transport, asyncio.Transport)
            await hello.write(mesh_pb2.ToRadio(want_config_id=9))
            await eventually(lambda: len(b.server.statuses()["one"].sessions) == 1)
            stalled_transport.pause_reading()
            async with App(port) as app:
                await app.handshake()
                before, count = len(app.received), 0
                async with asyncio.timeout(20):
                    while len(b.server.statuses()["one"].sessions) == 2:
                        # Fewer than the limit, so only a reader that stopped can reach it.
                        for _ in range(30):
                            count += 1
                            await b.source.radio(text("x" * 200, 10_000 + count))
                        await eventually(lambda total=before + count: len(app.received) == total)
                assert not app.closed
            # Its unread data must not keep the connection open on this side.
            with pytest.raises(ConnectionError):
                async with asyncio.timeout(10):
                    while True:
                        await hello.write(mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat()))
                        await asyncio.sleep(0.05)
            hello.writer.close()

    asyncio.run(scenario())


def test_a_slow_app_loses_measurements_before_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(virtual_node_sessions, "MAX_WAITING", 10)
    monkeypatch.setattr(virtual_node_sessions, "MAX_OPTIONAL", 4)

    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                # Without a pause, nothing is written between these, as for a slow reader.
                radio = b.server._radios[SOURCE]  # pyright: ignore[reportPrivateUsage]
                for number in range(8):
                    for body in (
                        packet(portnums_pb2.TELEMETRY_APP, b"", 1500 + number),
                        text(f"message {number}", 1600 + number),
                    ):
                        b.server._received(  # pyright: ignore[reportPrivateUsage]
                            SOURCE, radio, Received(body, None)
                        )
                await eventually(lambda: len(app.texts()) == 8)
                assert not app.closed
                kinds = [item.packet.decoded.portnum for item in app.received]
                assert kinds.count(portnums_pb2.TELEMETRY_APP) == 2

    asyncio.run(scenario())


def test_the_full_message_cache_stays_small_and_fast(capsys: pytest.CaptureFixture[str]) -> None:
    """The owner chose 250 messages. Android allows 12 seconds without progress, and the
    iPhone app expects an answer within 5 seconds of each heartbeat."""

    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            longest = 0
            for number in range(300):
                body = text("ä" * 116, 20_000 + number)
                longest = max(longest, len(body))
                await b.source.radio(body)
            async with App(port) as warm:
                await warm.handshake()
                await eventually(lambda: len(warm.texts()) == MAX_MESSAGES)
            async with App(port) as app:
                started = time.perf_counter()
                await app.handshake()
                await app.write(mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat()))
                await eventually(lambda: app.received[-1].HasField("queueStatus"))
                elapsed = time.perf_counter() - started
                sent = [
                    item.packet.id
                    for item in app.received
                    if item.packet.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
                ]
            assert sent == list(range(20_050, 20_300))
            total = MAX_MESSAGES * longest
            with capsys.disabled():
                print(f"\n250 messages: {total} bytes, handshake and heartbeat {elapsed:.3f} s")
            assert total < 256 * 1024 and elapsed < 2

    asyncio.run(scenario())


def test_a_deletion_purges_only_the_matching_cache_entry() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            endpoint = node(port)
            await b.start(endpoint)
            await b.source.radio(text("forget", 190))
            await b.source.radio(text("keep", 191))
            await eventually(lambda: len(b.server.cached()) == 2)
            removed, kept = b.server.cached()
            await b.use(endpoint, deleted=frozenset({removed}))
            assert b.server.cached() == (kept,)
            async with App(port) as app:
                await app.handshake()
                await eventually(lambda: "keep" in app.texts())
                assert app.texts() == ["keep"]

    asyncio.run(scenario())


def test_an_unavailable_deletion_check_skips_replay_but_keeps_the_live_stream() -> None:
    async def unavailable(_cached: tuple[ReplayPacket, ...]) -> None:
        return None

    async def scenario() -> None:
        async with bench(check_replay=unavailable) as b:
            port = free_port()
            await b.start(node(port))
            await b.source.radio(text("unchecked", 192))
            await eventually(lambda: bool(b.server.cached()))
            async with App(port) as app:
                await app.handshake()
                await b.source.radio(text("live", 193))
                await eventually(lambda: "live" in app.texts())
                assert app.texts() == ["live"]

    asyncio.run(scenario())


def test_a_failing_deletion_check_loses_no_message_of_any_app() -> None:
    async def scenario(answer: SessionPlan | None) -> None:
        checking, proceed = asyncio.Event(), asyncio.Event()

        async def check(cached: tuple[ReplayPacket, ...]) -> SessionPlan | None:
            if len(cached) == 2:
                return answer
            checking.set()
            await proceed.wait()
            return SessionPlan("epoch-one", ())

        async with bench(check_replay=check) as b:
            port = free_port()
            await b.start(node(port))
            await b.source.radio(text("before", 194))
            await eventually(lambda: bool(b.server.cached()))
            async with App(port) as first, App(port) as second:
                connecting = asyncio.create_task(first.handshake())
                await asyncio.wait_for(checking.wait(), 5)
                await b.source.radio(text("meanwhile", 195))
                await eventually(lambda: len(b.server.cached()) == 2)
                # The check of the second app fails while the first one still waits.
                await second.handshake()
                proceed.set()
                await connecting
                await b.source.radio(text("after", 196))
                await eventually(lambda: "after" in first.texts() and "after" in second.texts())
                assert first.texts() == ["before", "meanwhile", "after"]
                assert second.texts() == ["after"]

    for answer in (None, SessionPlan("another-epoch", ())):
        asyncio.run(scenario(answer))


def test_a_message_that_arrives_during_a_failing_deletion_check_is_kept() -> None:
    async def scenario(answer: SessionPlan | None) -> None:
        checking, proceed = asyncio.Event(), asyncio.Event()

        async def check(_cached: tuple[ReplayPacket, ...]) -> SessionPlan | None:
            checking.set()
            await proceed.wait()
            return answer

        async with bench(check_replay=check) as b:
            port = free_port()
            await b.start(node(port))
            await b.source.radio(text("unchecked", 197))
            await eventually(lambda: bool(b.server.cached()))
            async with App(port) as app:
                connecting = asyncio.create_task(app.handshake())
                await asyncio.wait_for(checking.wait(), 5)
                await b.source.radio(text("meanwhile", 198))
                await eventually(lambda: len(b.server.cached()) == 2)
                proceed.set()
                await connecting
                await eventually(lambda: "meanwhile" in app.texts())
                assert app.texts() == ["meanwhile"]

    for answer in (None, SessionPlan("another-epoch", ())):
        asyncio.run(scenario(answer))


def test_a_withheld_message_reaches_an_app_that_connects_after_it_was_recorded() -> None:
    async def scenario() -> None:
        withheld: set[ReplayPacket] = set()

        async def check(_cached: tuple[ReplayPacket, ...]) -> SessionPlan:
            return SessionPlan("epoch-one", (), withheld=frozenset(withheld))

        async with bench(check_replay=check) as b:
            port = free_port()
            await b.start(node(port))
            await b.source.radio(text("new", 199))
            await b.source.radio(text("other", 200))
            await eventually(lambda: len(b.server.cached()) == 2)
            withheld.add(b.server.cached()[0])
            for expected in (["other"], ["new", "other"]):
                async with App(port) as app:
                    await app.handshake()
                    await eventually(lambda app=app: "other" in app.texts())
                    assert app.texts() == expected
                withheld.clear()

    asyncio.run(scenario())


def test_old_messages_are_not_replayed() -> None:
    now = [utc_now()]

    async def scenario() -> None:
        async with bench(clock=lambda: now[0]) as b:
            port = free_port()
            await b.start(node(port))
            await b.source.radio(text("yesterday", 150))
            await asyncio.sleep(0.05)
            now[0] += timedelta(hours=24, seconds=1)
            async with App(port) as app:
                await app.handshake()
                await b.source.radio(text("today", 151))
                await eventually(lambda: bool(app.texts()))
                assert app.texts() == ["today"]

    asyncio.run(scenario())


def test_a_changed_endpoint_closes_its_apps_and_a_new_name_does_not() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port, moved = free_port(), free_port()
            await b.start(node(port))
            async with App(port) as app:
                await app.handshake()
                renamed = node(port)
                await b.use(replace(renamed, settings=replace(renamed.settings, name="New")))
                await app.write(mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat()))
                await eventually(lambda: app.received[-1].HasField("queueStatus"))
                await b.use(node(moved))
                await eventually(lambda: app.closed)
            async with App(moved) as app:
                await app.handshake()
            await b.use()
            await eventually(lambda: not b.source.serving)
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", moved)

    asyncio.run(scenario())


def test_a_connection_during_a_change_never_stays_on_the_old_endpoint() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            old = b.server._endpoints["one"]  # pyright: ignore[reportPrivateUsage]
            await b.use(node(port, max_sessions=2))
            reader = asyncio.StreamReader()
            async with App(port) as app:
                # The handler of a connection that was accepted before the change starts now.
                # Without a refusal, its session would wait for a first request instead.
                async with asyncio.timeout(2):
                    await b.server._app(  # pyright: ignore[reportPrivateUsage]
                        old, reader, app.writer
                    )
                assert old.sessions == {}

    asyncio.run(scenario())


def test_a_restored_database_starts_without_old_messages_or_sessions() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.use(node(port))
            await b.source.connect(b.path, generation=12)
            await b.source.ready()
            await eventually(lambda: b.server.statuses()["one"].radio_ready)
            await b.source.radio(text("before the restore", 160))
            async with App(port) as app:
                await app.handshake()
                await b.use(node(port), epoch="epoch-two")
                await eventually(lambda: app.closed)
            await eventually(lambda: b.source.reading.done())
            stale = Source(b.source.snapshot)
            await stale.connect(b.path, generation=9, epoch="epoch-one")
            await asyncio.wait_for(stale.reading, 5)
            fresh = Source(b.source.snapshot)
            # The restored database counts from an earlier generation.
            await fresh.connect(b.path, generation=3, epoch="epoch-two")
            await fresh.ready()
            await eventually(lambda: b.server.statuses()["one"].radio_ready)
            async with App(port) as app:
                await app.handshake()
                await fresh.radio(text("after", 161))
                await eventually(lambda: bool(app.texts()))
                assert app.texts() == ["after"]
            fresh.writer.close()

    asyncio.run(scenario())


def test_networks_open_only_when_chosen_and_configured() -> None:
    async def scenario() -> None:
        async with bench(tailnet="127.0.0.2") as b:
            port = free_port()
            await b.use(node(port))
            assert b.server.statuses()["one"].addresses == (f"127.0.0.1:{port}",)
            await b.use(node(port, tailnet=True))
            status = b.server.statuses()["one"]
            assert status.addresses == (f"127.0.0.1:{port}", f"127.0.0.2:{port}")
            assert status.code is None
            await b.use(node(port, lan=True))
            status = b.server.statuses()["one"]
            assert (status.state, status.code) == ("listening", "lan_address_not_configured")
            assert status.addresses == (f"127.0.0.1:{port}",)
            with socket.socket() as taken:
                taken.bind(("127.0.0.1", 0))
                taken.listen()
                used = int(taken.getsockname()[1])
                await b.use(node(used))
                status = b.server.statuses()["one"]
                assert (status.state, status.code) == ("failed", "port_in_use")
            await b.use(node(used))
            assert b.server.statuses()["one"].state == "listening"
        async with bench(lan="0.0.0.0") as b:
            await b.use(node(port, lan=True))
            status = b.server.statuses()["one"]
            assert (status.addresses, status.code) == ((f"0.0.0.0:{port}",), None)
        # A container reports the address outside it, and opens only the port that it publishes.
        async with bench(lan="0.0.0.0", container_endpoint=("192.0.2.10", port)) as b:
            await b.use(node(port, lan=True))
            status = b.server.statuses()["one"]
            assert (status.addresses, status.code) == ((f"192.0.2.10:{port}",), None)
            other = free_port()
            await b.use(node(other, lan=True))
            status = b.server.statuses()["one"]
            assert (status.addresses, status.code) == (
                (f"127.0.0.1:{other}",),
                "port_not_published",
            )
        async with bench(lan="::") as b:
            # The address for every IPv6 interface does not include IPv4.
            await b.use(node(port, lan=True))
            status = b.server.statuses()["one"]
            assert (status.addresses, status.code) == (
                (f"127.0.0.1:{port}", f"[::]:{port}"),
                None,
            )

    asyncio.run(scenario())


def test_the_request_burst_is_slowed_and_a_silent_connection_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(virtual_node_sessions, "REQUEST_BURST", 5)
    monkeypatch.setattr(virtual_node_sessions, "FIRST_REQUEST_SECONDS", 0.2)

    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as silent, App(port) as busy:
                started = time.perf_counter()
                for number in range(10):
                    await busy.text("burst", 300 + number)
                await eventually(lambda: len(b.source.requests) == 10)
                assert time.perf_counter() - started > 0.7
                await eventually(lambda: silent.closed)
                assert not busy.closed

    asyncio.run(scenario())


def test_malformed_frames_and_trickling_bytes_cannot_extend_the_first_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(virtual_node_sessions, "FIRST_REQUEST_SECONDS", 0.2)

    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as malformed, App(port) as trickle:
                malformed.writer.write(frame(b"\xff\xff"))
                for _ in range(20):
                    if trickle.closed:
                        break
                    trickle.writer.write(b"\x00")
                    await asyncio.sleep(0.04)
                assert malformed.closed and trickle.closed

    asyncio.run(scenario())


def test_a_framing_error_budget_ends_the_session_without_waiting_for_more_bytes() -> None:
    async def scenario() -> None:
        async with bench() as b:
            port = free_port()
            await b.start(node(port))
            async with App(port) as noise, App(port) as trailing:
                noise.writer.write(b"\0" * 64)
                beat = mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat())
                trailing.writer.write(frame(beat.SerializeToString()) + b"\0" * 64)
                await eventually(lambda: noise.closed and trailing.closed, 2)

    asyncio.run(scenario())


def test_the_limits_that_the_owner_chose() -> None:
    limits = (virtual_node_server.MAX_MESSAGES, virtual_node_server.MESSAGE_AGE)
    assert limits == (250, timedelta(hours=24))
