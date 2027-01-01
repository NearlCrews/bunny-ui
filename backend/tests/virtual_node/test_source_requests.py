"""Requests of apps inside the source process, when the link to the apps ends at a bad moment."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    CommandRadio,
    CommandRequest,
    CommandTarget,
)
from bunnyui.domain.observations import Protocol
from bunnyui.runtime.virtual_node_link import (
    LinkMessage,
    LinkWriter,
    Outcome,
    Request,
    Serve,
    encode,
    read_message,
    socket_path,
)
from bunnyui.runtime.virtual_node_source import VirtualNodeSource
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from sqlalchemy.exc import SQLAlchemyError

from .app_client import eventually
from .test_client_snapshot import PEER, capture, owned_handshake

OWN = capture(owned_handshake()).own_node


class Runtime:
    """Storage that answers only when the test lets it."""

    def __init__(self) -> None:
        self.entered, self.release = 0, Event()
        self.error: Exception | None = None
        self.broadcast = False

    def _wait(self) -> None:
        self.entered += 1
        assert self.release.wait(10)
        if self.error is not None:
            raise self.error

    def route(self, *_: object) -> tuple[CommandRadio, CommandTarget]:
        self._wait()
        network = "owned-network"
        return (
            CommandRadio("owned-source", network, Protocol.MESHTASTIC, f"!{OWN:08x}", 1, 3),
            CommandTarget(
                network,
                Protocol.MESHTASTIC,
                BROADCAST_ID if self.broadcast else f"!{PEER:08x}",
                False,
                self.broadcast,
            ),
        )

    def authorize_write(self, *_: object) -> None:
        self._wait()


class Queue:
    def __init__(self) -> None:
        self.submitted: list[CommandRequest] = []

    def submit(self, request: CommandRequest, *_: object, live_channel: str | None) -> None:
        self.submitted.append(request)

    def ended(self, _ids: frozenset[str]) -> dict[str, Any]:
        return {}


class Writer:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    async def write(self, payload: bytes) -> None:
        self.written.append(payload)


def app_packet(packet_id: int, port: portnums_pb2.PortNum, payload: bytes, to: int) -> bytes:
    message = mesh_pb2.ToRadio()
    message.packet.id, message.packet.to, message.packet.want_ack = packet_id, to, True
    message.packet.decoded.portnum, message.packet.decoded.payload = port, payload
    return message.SerializeToString()


@dataclass
class Bench:
    runtime: Runtime = field(default_factory=Runtime)
    queue: Queue = field(default_factory=Queue)
    writer: Writer = field(default_factory=Writer)
    links: list[tuple[asyncio.StreamWriter, list[LinkMessage]]] = field(
        default_factory=list[tuple[asyncio.StreamWriter, list[LinkMessage]]]
    )

    def outcomes(self, link: int) -> list[Outcome]:
        return [item for item in self.links[link][1] if isinstance(item, Outcome)]


@asynccontextmanager
async def bench() -> AsyncGenerator[Bench]:
    """One source process with a ready radio, and a listener in place of the session service."""
    b = Bench()
    session = SimpleNamespace(
        ready=True,
        node_id=OWN,
        command_hop_limit=3,
        pending_probe=False,
        channel_names=lambda: {0: "Fixture"},
    )
    settings = SimpleNamespace(expected_node_id=f"!{OWN:08x}", network_id="fixture-network")
    source = SimpleNamespace(
        id="owned-source", generation=1, revision=1, epoch="epoch-one", settings=settings
    )

    async def accept(reader: asyncio.StreamReader, stream: asyncio.StreamWriter) -> None:
        received: list[LinkMessage] = []
        b.links.append((stream, received))
        with suppress(OSError):
            while (message := await read_message(reader)) is not None:
                received.append(message)

    with TemporaryDirectory(prefix="bunny-") as name:
        path = socket_path(Path(name))
        subject = VirtualNodeSource(
            path,
            cast(Any, source),
            cast(Any, session),
            cast(Any, b.queue),
            cast(Any, b.runtime),
            lambda: True,
        )
        server = await asyncio.start_unix_server(accept, str(path))
        running = asyncio.create_task(subject.run(cast(Any, b.writer)))
        try:
            await eventually(lambda: bool(b.links))
            for message in owned_handshake():
                session.pending_probe = not message.HasField("config_complete_id")
                subject.receive(message.SerializeToString(), completed=not session.pending_probe)
            b.links[0][0].write(encode(Serve(True)))
            yield b
        finally:
            b.runtime.release.set()
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            server.close()


def text_request(token: int, packet_id: int, to: int = PEER) -> bytes:
    body = app_packet(packet_id, portnums_pb2.TEXT_MESSAGE_APP, b"Fictional words", to)
    return encode(Request(token, "one", body))


def rename_request(token: int, packet_id: int) -> bytes:
    change = admin_pb2.AdminMessage()
    change.set_owner.long_name = "Fictional"
    body = app_packet(packet_id, portnums_pb2.ADMIN_APP, change.SerializeToString(), OWN)
    return encode(Request(token, "one", body))


def test_a_request_never_outlives_the_link_that_delivered_it() -> None:
    async def scenario() -> None:
        async with bench() as b:
            first = b.links[0][0]
            first.write(text_request(1, 71) + rename_request(2, 72))
            await eventually(lambda: b.runtime.entered == 1)
            first.close()
            await eventually(lambda: len(b.links) == 2, 5)
            b.runtime.release.set()
            # The new service counts from one again, for another request.
            b.links[1][0].write(text_request(1, 73))
            await eventually(lambda: bool(b.queue.submitted))
            await asyncio.sleep(0.1)
            packets = [item.client.packet_id for item in b.queue.submitted if item.client]
            assert packets == [73] and b.writer.written == [] and b.outcomes(1) == []

    asyncio.run(scenario())


def test_a_message_for_a_channel_names_it_and_a_direct_message_does_not() -> None:
    async def scenario() -> None:
        async with bench() as b:
            b.runtime.release.set()
            b.links[0][0].write(text_request(1, 74))
            await eventually(lambda: len(b.queue.submitted) == 1)
            b.runtime.broadcast = True
            b.links[0][0].write(text_request(2, 75, 0xFFFFFFFF))
            await eventually(lambda: len(b.queue.submitted) == 2)
            names = [item.message.channel_name for item in b.queue.submitted if item.message]
            assert names == [None, "Fixture"]

    asyncio.run(scenario())


def test_a_change_without_its_audit_record_never_reaches_the_radio() -> None:
    async def scenario() -> None:
        async with bench() as b:
            b.runtime.error = SQLAlchemyError("fictional outage")
            b.runtime.release.set()
            b.links[0][0].write(rename_request(1, 72))
            await eventually(lambda: bool(b.outcomes(0)))
            assert b.outcomes(0) == [Outcome(1, "refused", "storage_unavailable")]
            assert b.writer.written == []
            # The same change is written once its record is stored.
            b.runtime.error = None
            b.links[0][0].write(rename_request(2, 73))
            await eventually(lambda: len(b.outcomes(0)) == 2)
            assert b.outcomes(0)[1] == Outcome(2, "sent") and len(b.writer.written) == 1

    asyncio.run(scenario())


def test_stopping_service_cancels_queued_and_in_progress_settings_requests() -> None:
    async def scenario() -> None:
        async with bench() as b:
            writer = b.links[0][0]
            writer.write(rename_request(1, 72) + rename_request(2, 73))
            await eventually(lambda: b.runtime.entered == 1)
            writer.write(encode(Serve(False)) + encode(Serve(True)))
            await eventually(lambda: bool(b.outcomes(0)))
            b.runtime.release.set()
            await eventually(lambda: len(b.outcomes(0)) == 2)
            assert b.writer.written == [] and b.runtime.entered == 1
            assert all(item.state == "refused" for item in b.outcomes(0))

    asyncio.run(scenario())


def test_a_frame_too_large_after_restoring_the_password_is_never_authorized() -> None:
    async def scenario() -> None:
        async with bench() as b:
            b.runtime.release.set()
            change = admin_pb2.AdminMessage()
            network = change.set_config.network
            network.ntp_server = "x" * 470
            large = app_packet(72, portnums_pb2.ADMIN_APP, change.SerializeToString(), OWN)
            assert len(large) <= 512
            b.links[0][0].write(encode(Request(1, "one", large)))
            await eventually(lambda: bool(b.outcomes(0)))
            assert b.outcomes(0) == [Outcome(1, "refused", "command_frame_limit")]
            assert b.runtime.entered == 0 and b.writer.written == []
            network.ntp_server = "clock.example"
            small = app_packet(73, portnums_pb2.ADMIN_APP, change.SerializeToString(), OWN)
            b.links[0][0].write(encode(Request(2, "one", small)))
            await eventually(lambda: len(b.outcomes(0)) == 2)
            payload = mesh_pb2.ToRadio.FromString(b.writer.written[0]).packet.decoded.payload
            sent = admin_pb2.AdminMessage.FromString(payload)
            assert sent.set_config.network.wifi_psk == "fixture-wifi-password"

    asyncio.run(scenario())


def test_teardown_never_flushes_while_the_background_writer_drains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        order: list[str] = []

        async def blocked(_link: LinkWriter) -> None:
            if not started.is_set():
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    order.append("ended")
            else:
                order.append("flush")

        monkeypatch.setattr(LinkWriter, "flush", blocked)
        async with bench() as b:
            await asyncio.wait_for(started.wait(), 2)
            b.links[0][0].close()
            await eventually(lambda: len(order) >= 2)
            assert order[:2] == ["ended", "flush"]

    asyncio.run(scenario())
