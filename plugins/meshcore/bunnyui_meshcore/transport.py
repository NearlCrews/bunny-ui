"""Bounded links to one explicit MeshCore radio. Frames and lines remain opaque here.

A companion speaks length-prefixed frames over serial or TCP, and one whole frame per
notification over Bluetooth. A repeater speaks a line-based console over serial or TCP.
"""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from typing import Protocol

from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui_radio_io.bluez import NotifyingBleClient, ble_client
from bunnyui_radio_io.errors import ErrorCode, TransportError
from bunnyui_radio_io.health import LinkHealth, LinkOperations
from bunnyui_radio_io.serial_port import open_serial_port
from bunnyui_radio_io.streams import ByteStream, SerialStream, TcpStream, open_port_in_thread

from .framing import FrameDecoder, LineDecoder, frame

# Nordic UART names its characteristics from the radio's point of view.
UART_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
UART_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
MAX_FRAME = 512
MAX_COMMAND = 158  # The repeater console holds 160 bytes with its terminators.
MAX_PENDING_NOTIFICATIONS = 256
READ_CHUNK = 4096


class MeshCoreLink(Protocol):
    @property
    def health(self) -> LinkHealth: ...

    async def read(self) -> bytes: ...

    async def write(self, payload: bytes) -> None: ...

    async def close(self) -> None: ...


# Nordic UART only notifies, so a MeshCore client never needs to read a value.
BleClient = NotifyingBleClient
BleClientFactory = Callable[[str, Callable[[object], None]], Awaitable[BleClient]]


class Decoder(Protocol):
    """Split a stream into records, and close for good once the stream is unusable."""

    @property
    def closed(self) -> bool: ...

    def feed(self, data: bytes) -> tuple[bytes, ...]: ...

    def finish(self) -> None: ...


def console_line(payload: bytes) -> bytes:
    """Terminate one console command. Embedded terminators would start another one."""
    command = payload.rstrip(b"\r\n")
    if not 1 <= len(command) <= MAX_COMMAND or any(not 32 <= value < 127 for value in command):
        raise ValueError("invalid console command")
    return command + b"\r"


class RecordLink(LinkOperations):
    """Queue whole received records, and count each one that nobody can read anymore."""

    def __init__(self, timeout: float) -> None:
        super().__init__(timeout)
        self.pending: deque[bytes] = deque()
        self.closed = False

    def discard(self, count: int) -> None:
        self._health = replace(self._health, dropped_frames=self._health.dropped_frames + count)

    def end(self) -> None:
        """Refuse later reads. Partial bytes and later arrivals have no known count."""
        self.closed = True
        self.discard(len(self.pending))
        self.pending.clear()


class StreamLink(RecordLink):
    """One decoded frame or line per read, over any ordered byte stream."""

    def __init__(
        self,
        stream: ByteStream,
        timeout: float,
        decoder: Decoder,
        encode: Callable[[bytes], bytes],
        *,
        initial_health: LinkHealth | None = None,
    ) -> None:
        super().__init__(timeout)
        if initial_health is not None:
            self._health = initial_health
        self.stream, self.decoder, self.encode = stream, decoder, encode
        self.ended: ErrorCode | None = None
        self.read_lock = asyncio.Lock()
        self.write_lock = asyncio.Lock()

    async def read(self) -> bytes:
        async def receive() -> bytes:
            async with self.read_lock:
                while True:
                    if self.closed:
                        raise TransportError("closed")
                    # Records completed before the stream ended are still valid.
                    if self.pending:
                        return self.pending.popleft()
                    if self.ended is not None:
                        raise TransportError(self.ended)
                    chunk = await self.stream.receive()
                    if not self.closed:
                        self._decode(chunk)

        return await self.operation(receive, "read", measure_slow=False)

    def _decode(self, chunk: bytes) -> None:
        """Queue the chunk's records, and remember why nothing can follow them."""
        try:
            if chunk:
                self.pending.extend(self.decoder.feed(chunk))
            else:
                self.decoder.finish()
                self.ended = "disconnected"
        except ValueError:
            self.ended = "invalid_frame"
        if self.decoder.closed and self.ended is None:
            # Noise after the last valid frame exhausted the error budget.
            self.ended = "invalid_frame"

    async def write(self, payload: bytes) -> None:
        try:
            encoded = self.encode(payload)
        except ValueError:
            raise TransportError("invalid_payload") from None

        async def send() -> None:
            async with self.write_lock:
                if self.closed:
                    raise TransportError("closed")
                await self.stream.send(encoded)

        try:
            await self.operation(send, "write")
        except BaseException:
            # An interrupted write has an unknown prefix on the wire.
            await self.close()
            raise

    async def close(self) -> None:
        self.end()
        await self.cleanup(self.stream.close)


class BleLink(RecordLink):
    """Nordic UART carries one whole frame per notification, and nothing to poll.

    The radio does not repeat a notification. A full buffer therefore discards the
    newest frame and counts it, and closing counts the frames still queued, so that
    the collector can report every known loss.
    """

    def __init__(self, timeout: float) -> None:
        super().__init__(timeout)
        self.client: BleClient | None = None
        self.wake = asyncio.Event()
        self.disconnected = False
        self.read_lock = asyncio.Lock()
        self.gatt_lock = asyncio.Lock()
        self.loop = asyncio.get_running_loop()

    def on_disconnect(self, _client: object) -> None:
        def disconnected() -> None:
            self.disconnected = True
            self.wake.set()

        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(disconnected)

    def on_notification(self, _characteristic: object, payload: bytearray) -> None:
        # A notification after closing belongs to a session that already ended.
        if payload and not self.closed and not self.loop.is_closed():
            # Copy now, because the backend can reuse its buffer.
            self.loop.call_soon_threadsafe(self._accept, bytes(payload))

    def _accept(self, payload: bytes) -> None:
        # The link can close between a notification's arrival and this callback.
        full = self.closed or len(self.pending) >= MAX_PENDING_NOTIFICATIONS
        if full or len(payload) > MAX_FRAME:
            self.discard(1)
            return
        self.pending.append(payload)
        self.wake.set()

    async def connect(self, endpoint: str, factory: BleClientFactory) -> None:
        async def connect() -> None:
            self.client = await factory(endpoint, self.on_disconnect)
            await self.client.connect()
            await self.client.start_notify(UART_TX_UUID, self.on_notification)

        try:
            await self.operation(connect, "connect")
        except BaseException:
            await self.close()
            raise

    async def read(self) -> bytes:
        async def receive() -> bytes:
            async with self.read_lock:
                while True:
                    if self.closed:
                        raise TransportError("closed")
                    # Frames that arrived before a disconnection are still valid.
                    if self.pending:
                        return self.pending.popleft()
                    if self.disconnected or self.client is None or not self.client.is_connected:
                        raise TransportError("disconnected")
                    self.wake.clear()
                    await self.wake.wait()

        return await self.operation(receive, "read", measure_slow=False)

    async def write(self, payload: bytes) -> None:
        if not 1 <= len(payload) <= MAX_FRAME:
            raise TransportError("invalid_payload")

        async def send() -> None:
            async with self.gatt_lock:
                if self.closed:
                    raise TransportError("closed")
                if self.disconnected or self.client is None or not self.client.is_connected:
                    raise TransportError("disconnected")
                # A frame is one characteristic value, never guessed MTU chunks.
                await self.client.write_gatt_char(UART_RX_UUID, payload, response=True)

        try:
            await self.operation(send, "write")
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        self.end()
        self.wake.set()
        if self.client is not None:
            await self.cleanup(self.client.disconnect)


async def _serial_stream(settings: MeshCoreSettings) -> SerialStream:
    port = await open_port_in_thread(open_serial_port, settings.endpoint, settings.baudrate)
    return SerialStream(port, max_read=READ_CHUNK)


async def _open_ble(
    settings: MeshCoreSettings,
    factory: BleClientFactory,
    open_failed: Callable[[LinkHealth], None] | None,
) -> BleLink:
    link = BleLink(settings.operation_timeout_seconds)
    try:
        await link.connect(settings.endpoint, factory)
    except BaseException:
        # A failed connect has already closed the link, so these counts are final.
        if open_failed is not None:
            open_failed(link.health)
        raise
    return link


async def _open_stream(settings: MeshCoreSettings) -> StreamLink:
    health = LinkOperations(settings.operation_timeout_seconds)

    async def stream() -> ByteStream:
        if settings.transport == "serial":
            return await _serial_stream(settings)
        reader, writer = await asyncio.open_connection(settings.endpoint, settings.port)
        return TcpStream(reader, writer, max_read=READ_CHUNK)

    companion = settings.source_type == "companion"
    return StreamLink(
        await health.operation(stream, "connect"),
        settings.operation_timeout_seconds,
        FrameDecoder() if companion else LineDecoder(),
        frame if companion else console_line,
        initial_health=health.health,
    )


@asynccontextmanager
async def open_link(
    settings: MeshCoreSettings,
    *,
    ble_client_factory: BleClientFactory | None = None,
    ble_recovery_allowed: Callable[[], bool] | None = None,
    ble_open_failed: Callable[[LinkHealth], None] | None = None,
) -> AsyncGenerator[MeshCoreLink]:
    """Connect only to the explicit endpoint; reconnect belongs to the supervisor.

    Pass ble_recovery_allowed only for a Bluetooth device the host reserves for
    BunnyUI. None always refuses a connected device. An injected factory ignores it.

    A radio can notify before a Bluetooth open fails or is canceled, and then no link
    is yielded. ble_open_failed receives that closed link's final health once, before
    the error propagates. A yielded link reports its own health instead.
    """
    link: MeshCoreLink
    if settings.transport == "ble":
        factory: BleClientFactory = ble_client
        if ble_client_factory is not None:
            factory = ble_client_factory
        elif ble_recovery_allowed is not None:
            factory = partial(ble_client, recovery_allowed=ble_recovery_allowed)
        link = await _open_ble(settings, factory, ble_open_failed)
    else:
        link = await _open_stream(settings)
    try:
        yield link
    finally:
        await link.close()
