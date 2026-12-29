"""Synthetic Nordic UART clients, loopback gateways, and owned pseudo terminals."""

import asyncio
import os
import pty
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

import pytest
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui_meshcore.framing import FrameDecoder, LineDecoder, frame
from bunnyui_meshcore.transport import (
    MAX_FRAME,
    MAX_PENDING_NOTIFICATIONS,
    UART_RX_UUID,
    UART_TX_UUID,
    BleClient,
    BleLink,
    Decoder,
    StreamLink,
    console_line,
    open_link,
)
from bunnyui_radio_io.errors import TransportError
from bunnyui_radio_io.health import LinkHealth

KEY = "a1" * 32
ADDRESS = "AA:BB:CC:DD:EE:01"


def settings(**changes: Any) -> MeshCoreSettings:
    values: dict[str, Any] = {
        "name": "Fictional radio",
        "network_id": "fictional-network",
        "source_type": "companion",
        "transport": "tcp",
        "endpoint": "127.0.0.1",
        "expected_public_key": KEY,
        "operation_timeout_seconds": 2,
        "handshake_timeout_seconds": 15,
        **changes,
    }
    return MeshCoreSettings(**values)


def incoming(payload: bytes) -> bytes:
    """Encode the radio's direction of the companion stream."""
    return b">" + len(payload).to_bytes(2, "little") + payload


class FakeUart:
    """A paired client that offers no method for polling, scanning, or pairing."""

    def __init__(self) -> None:
        self.is_connected = False
        self.disconnected: Callable[[object], None] = lambda _client: None
        self.notify: Callable[[object, bytearray], None] = lambda _source, _payload: None
        self.writes: list[bytes] = []
        self.active = self.maximum_active = self.close_count = 0
        self.write_delay = 0.0
        self.stall_connect = self.stall_write = self.stall_close = False
        self.stall_notify = False

    async def connect(self) -> None:
        self.is_connected = True
        if self.stall_connect:
            await asyncio.Event().wait()

    async def disconnect(self) -> None:
        self.close_count += 1
        self.is_connected = False
        if self.stall_close:
            await asyncio.Event().wait()

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert characteristic == UART_TX_UUID
        self.notify = callback
        if self.stall_notify:
            # An empty notification carries no frame, so it is never a loss.
            for payload in (b"first", b"", b"second"):
                self.receive(payload)
            await asyncio.Event().wait()

    async def write_gatt_char(self, characteristic: str, data: bytes, *, response: bool) -> None:
        assert characteristic == UART_RX_UUID and response is True
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        try:
            if self.stall_write:
                await asyncio.Event().wait()
            await asyncio.sleep(self.write_delay)
            self.writes.append(data)
        finally:
            self.active -= 1

    async def factory(self, endpoint: str, disconnected: Callable[[object], None]) -> BleClient:
        assert endpoint == ADDRESS
        self.disconnected = disconnected
        return self

    def receive(self, payload: bytes) -> None:
        """Deliver one notification through a buffer that the backend then reuses."""
        buffer = bytearray(payload)
        self.notify(object(), buffer)
        buffer[:] = b"\0" * len(buffer)

    def lose_connection(self) -> None:
        self.is_connected = False
        self.disconnected(self)


async def connected(client: FakeUart, timeout: float = 0.1) -> BleLink:
    link = BleLink(timeout)
    await link.connect(ADDRESS, client.factory)
    return link


async def failure(operation: Awaitable[object]) -> str:
    with pytest.raises(TransportError) as raised:
        await operation
    assert str(raised.value.code) in str(raised.value)
    return raised.value.code


def test_ble_notifications_are_whole_ordered_frames_and_writes_do_not_overlap() -> None:
    async def scenario() -> None:
        client = FakeUart()
        client.write_delay = 0.005
        async with open_link(
            settings(transport="ble", endpoint=ADDRESS), ble_client_factory=client.factory
        ) as link:
            # Bytes that resemble a stream header stay part of the payload.
            client.receive(b">\x01\x00a")
            client.receive(b"second")
            assert [await link.read(), await link.read()] == [b">\x01\x00a", b"second"]
            await asyncio.gather(link.write(b"one"), link.write(b"two"))
            assert client.writes == [b"one", b"two"] and client.maximum_active == 1
            for invalid in (b"", b"x" * (MAX_FRAME + 1)):
                assert await failure(link.write(invalid)) == "invalid_payload"
            assert len(client.writes) == 2
        assert client.close_count == 1

    asyncio.run(scenario())


def test_ble_quiet_radio_times_out_without_closing_and_keeps_the_next_frame() -> None:
    async def scenario() -> None:
        client = FakeUart()
        link = await connected(client, 0.04)
        assert await failure(link.read()) == "read_timeout"
        assert client.is_connected and link.health.timeouts == 1
        assert link.health.slow_operations == 0
        reading = asyncio.create_task(link.read())
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        client.receive(b"after-cancel")
        assert await link.read() == b"after-cancel"
        await link.close()

    asyncio.run(scenario())


def test_ble_overflow_is_bounded_and_counted_instead_of_silent() -> None:
    async def scenario() -> None:
        client = FakeUart()
        link = await connected(client)
        for number in range(MAX_PENDING_NOTIFICATIONS + 3):
            client.receive(number.to_bytes(2, "big"))
        client.receive(b"x" * (MAX_FRAME + 1))
        await asyncio.sleep(0)
        assert link.health.dropped_frames == 4
        # The oldest frames survive in order, and reading makes room again.
        for number in range(MAX_PENDING_NOTIFICATIONS):
            assert await link.read() == number.to_bytes(2, "big")
        client.receive(b"later")
        assert await link.read() == b"later" and link.health.dropped_frames == 4
        await link.close()

    asyncio.run(scenario())


def test_ble_disconnect_delivers_received_frames_and_then_ends() -> None:
    async def scenario() -> None:
        client = FakeUart()
        link = await connected(client, 1)
        client.receive(b"last")
        client.lose_connection()
        await asyncio.sleep(0)
        assert await link.read() == b"last"
        assert await failure(link.read()) == "disconnected"
        assert await failure(link.write(b"late")) == "disconnected"
        await link.close()
        assert client.close_count == 1 and not client.writes

    asyncio.run(scenario())


def test_ble_stalled_operations_are_bounded_and_always_disconnect() -> None:
    async def scenario() -> None:
        stalled = FakeUart()
        stalled.stall_connect = True
        async with asyncio.timeout(1):
            assert await failure(connected(stalled, 0.03)) == "connect_timeout"
        assert stalled.close_count == 1

        client = FakeUart()
        client.stall_write = client.stall_close = True
        link = await connected(client, 0.03)
        async with asyncio.timeout(1):
            assert await failure(link.write(b"unknown-fate")) == "write_timeout"
            assert await failure(link.read()) == "closed"
            await link.close()
        assert client.close_count == 1 and not client.writes

    asyncio.run(scenario())


def test_only_a_failed_ble_open_reports_its_final_health() -> None:
    reports: list[LinkHealth] = []

    async def use(client: FakeUart) -> None:
        async with open_link(
            settings(transport="ble", endpoint=ADDRESS),
            ble_client_factory=client.factory,
            ble_open_failed=reports.append,
        ) as link:
            client.receive(b"unread")
            await asyncio.sleep(0)
        # A yielded link keeps its own account, so its losses are not reported twice.
        assert link.health.dropped_frames == 1

    async def scenario() -> None:
        await use(FakeUart())
        assert reports == []

        client = FakeUart()
        client.stall_notify = client.stall_close = True
        async with asyncio.timeout(10):
            assert await failure(use(client)) == "connect_timeout"
        (health,) = reports
        # The report follows cleanup, so it includes the stalled disconnect.
        assert (health.dropped_frames, health.timeouts, health.slow_operations) == (2, 2, 2)
        client.receive(b"late")
        await asyncio.sleep(0)
        assert reports == [health] and client.close_count == 1

    asyncio.run(scenario())


def test_default_ble_client_receives_only_explicit_recovery_authority() -> None:
    calls: list[dict[str, object]] = []
    client = FakeUart()

    async def shared(
        endpoint: str, disconnected: Callable[[object], None], **options: object
    ) -> BleClient:
        calls.append(options)
        return await client.factory(endpoint, disconnected)

    def allowed() -> bool:
        return True

    async def scenario() -> None:
        ble = settings(transport="ble", endpoint=ADDRESS)
        async with open_link(ble):
            pass
        async with open_link(ble, ble_recovery_allowed=allowed):
            pass
        async with open_link(ble, ble_client_factory=client.factory, ble_recovery_allowed=allowed):
            pass

    with patch("bunnyui_meshcore.transport.ble_client", shared):
        asyncio.run(scenario())
    assert calls == [{}, {"recovery_allowed": allowed}] and client.close_count == 3


@asynccontextmanager
async def gateway(
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
) -> AsyncGenerator[int]:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await handler(reader, writer)
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


def test_tcp_companion_reassembles_fragments_and_reports_the_end() -> None:
    received: list[bytes] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readexactly(len(frame(b"request"))))
        wire = incoming(b"first") + incoming(b"second")
        for part in (wire[:4], wire[4:10], wire[10:]):
            writer.write(part)
            await writer.drain()
            await asyncio.sleep(0.01)

    async def scenario() -> None:
        async with (
            gateway(handler) as port,
            open_link(settings(port=port)) as link,
        ):
            await link.write(b"request")
            assert [await link.read(), await link.read()] == [b"first", b"second"]
            assert await failure(link.read()) == "disconnected"

    asyncio.run(scenario())
    assert received == [b"<\x07\x00request"]


class FakeStream:
    """Return each chunk once, where an empty one is EOF, and then stay quiet."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = list(chunks)

    async def receive(self) -> bytes:
        if not self.chunks:
            await asyncio.Event().wait()
        return self.chunks.pop(0)

    async def send(self, payload: bytes) -> None:
        raise AssertionError("These tests only read")

    async def close(self) -> None:
        pass


VALID, GARBAGE = incoming(b"valid"), b"x" * 64


@pytest.mark.parametrize(
    ("decoder", "chunks", "code"),
    [
        (FrameDecoder, (VALID + GARBAGE,), "invalid_frame"),
        (FrameDecoder, (VALID, GARBAGE), "invalid_frame"),
        (FrameDecoder, (VALID + incoming(b"cut")[:-1], b""), "invalid_frame"),
        (FrameDecoder, (VALID + b">", b""), "invalid_frame"),
        (FrameDecoder, (VALID, b""), "disconnected"),
        (LineDecoder, (b"valid\r\ncut", b""), "invalid_frame"),
        (LineDecoder, (b"valid\r\n", b""), "disconnected"),
    ],
)
def test_stream_end_follows_the_last_valid_record_without_waiting(
    decoder: Callable[[], Decoder], chunks: tuple[bytes, ...], code: str
) -> None:
    async def scenario() -> None:
        link = StreamLink(FakeStream(*chunks), 30, decoder(), frame)
        async with asyncio.timeout(1):
            assert await link.read() == b"valid"
            # The reason stays the same, however often the ended stream is read.
            assert [await failure(link.read()) for _ in range(2)] == [code, code]
        await link.close()
        assert link.health.dropped_frames == link.health.timeouts == 0

    asyncio.run(scenario())


def test_closing_a_stream_counts_complete_records_that_nobody_read() -> None:
    async def scenario() -> None:
        wire = VALID * 3 + incoming(b"cut")[:-1]
        link = StreamLink(FakeStream(wire), 1, FrameDecoder(), frame)
        assert await link.read() == b"valid"
        for _ in range(2):
            await link.close()
            # The partial frame has no known count, and a repeated close adds nothing.
            assert link.health.dropped_frames == 2
        assert await failure(link.read()) == "closed"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("source_type", "wire"),
    [("companion", VALID + VALID[:-1]), ("repeater_log", b"valid\r\nincomplete")],
)
def test_tcp_peer_closing_within_a_record_reports_damage(source_type: str, wire: bytes) -> None:
    async def handler(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(wire)
        await writer.drain()

    async def scenario() -> None:
        async with (
            gateway(handler) as port,
            open_link(settings(port=port, source_type=source_type)) as link,
        ):
            assert await link.read() == b"valid"
            assert await failure(link.read()) == "invalid_frame"

    asyncio.run(scenario())


def test_serial_noise_after_a_valid_frame_fails_while_the_peer_stays_quiet() -> None:
    async def scenario() -> None:
        master, slave = pty.openpty()
        try:
            companion = settings(
                transport="serial",
                endpoint=os.ttyname(slave),
                operation_timeout_seconds=15,
            )
            async with open_link(companion) as link, asyncio.timeout(5):
                os.write(master, VALID + GARBAGE)
                assert await link.read() == b"valid"
                assert await failure(link.read()) == "invalid_frame"
                assert link.health.timeouts == 0
        finally:
            os.close(master)
            os.close(slave)

    asyncio.run(scenario())


def test_tcp_connection_failure_has_a_finite_code_without_the_endpoint() -> None:
    async def scenario() -> None:
        async with gateway(lambda _reader, _writer: asyncio.sleep(0)) as port:
            pass

        async def attempt() -> None:
            async with open_link(settings(port=port)):
                raise AssertionError("A closed port must not yield a link")

        with pytest.raises(TransportError) as raised:
            await attempt()
        assert raised.value.code == "connect_failed"
        assert "127.0.0.1" not in str(raised.value)

    asyncio.run(scenario())


def test_serial_repeater_uses_a_line_console_on_an_owned_pseudo_terminal() -> None:
    async def scenario() -> None:
        master, slave = pty.openpty()
        os.set_blocking(master, False)
        try:
            repeater = settings(
                source_type="repeater_log", transport="serial", endpoint=os.ttyname(slave)
            )
            async with open_link(repeater) as link:
                reading = asyncio.create_task(link.read())
                for value in b"fictional reply\r\n":
                    os.write(master, bytes([value]))
                    await asyncio.sleep(0)
                assert (await reading).strip() == b"fictional reply"
                await link.write(b"get role")
                assert os.read(master, 64) == b"get role\r"
                assert await failure(link.write(b"ver\rreboot")) == "invalid_payload"
                with pytest.raises(BlockingIOError):
                    os.read(master, 64)
        finally:
            os.close(master)
            os.close(slave)

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", [b"", b"\r", b"\n", b"\r\n"])
def test_console_commands_have_exactly_one_terminator(ending: bytes) -> None:
    assert console_line(b"ver" + ending) == b"ver\r"


@pytest.mark.parametrize(
    "command", [b"", b"\r\n", b"ver\nreboot", b"ver\x00", b"caf\xc3\xa9", b"x" * 159]
)
def test_unsafe_console_commands_are_rejected(command: bytes) -> None:
    with pytest.raises(ValueError):
        console_line(command)


def test_cancelled_serial_open_closes_its_late_descriptor() -> None:
    opening, release, closed = threading.Event(), threading.Event(), threading.Event()

    class Port:
        def fileno(self) -> int:
            raise AssertionError("A canceled open must not become an active stream")

        def close(self) -> None:
            closed.set()

    def delayed(_endpoint: str, _baudrate: int) -> Port:
        opening.set()
        assert release.wait(5)
        return Port()

    async def scenario() -> None:
        async def use() -> None:
            async with open_link(settings(transport="serial", endpoint="/dev/fictional")):
                raise AssertionError("A canceled open must not yield a link")

        task = asyncio.create_task(use())
        try:
            assert await asyncio.to_thread(opening.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        assert await asyncio.to_thread(closed.wait, 5)

    with patch("bunnyui_meshcore.transport.open_serial_port", delayed):
        asyncio.run(scenario())
