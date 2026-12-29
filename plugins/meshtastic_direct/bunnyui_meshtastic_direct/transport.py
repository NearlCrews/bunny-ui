"""Bounded Linux radio transports. Payloads remain opaque to this module."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import Protocol, cast

from bunnyui.domain.radio_settings import RadioTransport
from bunnyui_radio_io.bluez import BleClient as BleClient
from bunnyui_radio_io.bluez import ble_client as _ble_client
from bunnyui_radio_io.errors import ErrorCode as ErrorCode
from bunnyui_radio_io.errors import RadioTransportError as RadioTransportError
from bunnyui_radio_io.health import LinkHealth, LinkOperations
from bunnyui_radio_io.streams import (
    ByteStream,
    SerialPort,
    SerialStream,
    TcpStream,
    observe_late_failure,
    open_port_in_thread,
)

from .framing import MAX_PAYLOAD, FrameDecoder, FramingError, frame
from .serial_port import open_serial_port

SERVICE_UUID = "6ba1b218-15a8-461f-9fa8-5dcae273eafd"
TORADIO_UUID = "f75c76d2-129e-4dad-a1dd-7866124401e7"
FROMRADIO_UUID = "2c55e69e-4993-11ed-b878-0242ac120002"
FROMNUM_UUID = "ed9da18c-a800-4f66-a670-aa7547e34453"
SERIAL_FRAMING_ERRORS = 65_536
READ_CHUNK = MAX_PAYLOAD + 4  # One payload and its frame header.


class LinkSettings(Protocol):
    """The part of a source that opens its radio. A radio without a source has only this."""

    @property
    def transport(self) -> RadioTransport: ...

    @property
    def endpoint(self) -> str: ...

    @property
    def port(self) -> int: ...

    @property
    def baudrate(self) -> int: ...

    @property
    def operation_timeout_seconds(self) -> float: ...


class RadioLink(Protocol):
    @property
    def health(self) -> LinkHealth: ...

    async def read(self) -> bytes: ...

    async def write(self, payload: bytes) -> None: ...

    async def close(self) -> None: ...


BleClientFactory = Callable[[str, Callable[[object], None]], Awaitable[BleClient]]


class TcpByteStream(TcpStream):
    """A TCP stream that reads at most one maximum-size frame at a time."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        super().__init__(reader, writer, max_read=READ_CHUNK)


class _SerialStream(SerialStream):
    """A serial stream that reads at most one maximum-size frame at a time."""

    def __init__(self, port: SerialPort) -> None:
        super().__init__(port, max_read=READ_CHUNK)


class StreamRadioLink(LinkOperations):
    def __init__(
        self,
        stream: ByteStream,
        timeout: float,
        *,
        initial_health: LinkHealth | None = None,
        startup_errors: int = 4096,
        max_errors: int = 64,
    ) -> None:
        super().__init__(timeout)
        if initial_health is not None:
            self._health = initial_health
        self.stream = stream
        self.decoder = FrameDecoder(startup_errors=startup_errors, max_errors=max_errors)
        self.pending: deque[bytes] = deque()
        self.read_lock = asyncio.Lock()
        self.write_lock = asyncio.Lock()
        self.closed = False
        self.ended = False

    async def read(self) -> bytes:
        async def receive() -> bytes:
            async with self.read_lock:
                while True:
                    if self.closed:
                        raise RadioTransportError("closed")
                    if self.pending:
                        return self.pending.popleft()
                    # Noise after the last valid frame used up the error budget. EOF
                    # also closes the decoder, but must keep reporting disconnected.
                    if self.decoder.closed and not self.ended:
                        raise RadioTransportError("invalid_frame")
                    chunk = await self.stream.receive()
                    try:
                        if not chunk:
                            self.ended = True
                            self.decoder.finish()
                            raise RadioTransportError("disconnected")
                        self.pending.extend(self.decoder.feed(chunk))
                    except FramingError:
                        raise RadioTransportError("invalid_frame") from None

        return await self.operation(receive, "read", measure_slow=False)

    async def write(self, payload: bytes) -> None:
        try:
            framed = frame(payload)
        except FramingError:
            raise RadioTransportError("invalid_payload") from None

        async def send() -> None:
            async with self.write_lock:
                if self.closed:
                    raise RadioTransportError("closed")
                await self.stream.send(framed)

        try:
            await self.operation(send, "write")
        except BaseException:
            # An interrupted stream write has an unknown prefix on the wire.
            await self.close()
            raise

    async def close(self) -> None:
        self.closed = True
        await self.cleanup(self.stream.close)


class BleRadioLink(LinkOperations):
    """FromNum is a wake hint. Polling recovers dropped notifications."""

    def __init__(self, timeout: float, *, poll_interval: float = 0.5) -> None:
        super().__init__(timeout)
        self.client: BleClient | None = None
        self.poll_interval = poll_interval
        self.polling: asyncio.Task[bytes] | None = None
        self.wake = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.read_lock = asyncio.Lock()
        self.gatt_lock = asyncio.Lock()
        self.closed = False
        self.loop = asyncio.get_running_loop()

    def on_disconnect(self, _client: object) -> None:
        def disconnected() -> None:
            self.disconnected.set()
            self.wake.set()

        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(disconnected)

    def on_notification(self, _characteristic: object, _payload: bytearray) -> None:
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.wake.set)

    async def connect(self, endpoint: str, factory: BleClientFactory) -> None:
        async def connect() -> None:
            self.client = await factory(endpoint, self.on_disconnect)
            await self.client.connect()
            await self.client.start_notify(FROMNUM_UUID, self.on_notification)

        try:
            await self.operation(connect, "connect")
        except BaseException:
            await self.close()
            raise

    def _client(self) -> BleClient:
        if self.closed:
            raise RadioTransportError("closed")
        if self.disconnected.is_set() or self.client is None or not self.client.is_connected:
            raise RadioTransportError("disconnected")
        return self.client

    async def _poll(self) -> bytes:
        """Finish one destructive queue read under its own deadline, or close the link."""
        try:
            async with self.gatt_lock:
                return bytes(
                    await self.operation(
                        lambda: self._client().read_gatt_char(FROMRADIO_UUID), "read"
                    )
                )
        except RadioTransportError as error:
            # The radio may already have removed the record, so its fate is unknown.
            await self.close()
            # read_timeout means a quiet radio whose link is still usable.
            raise RadioTransportError(
                cast(ErrorCode, "read_failed" if error.code == "read_timeout" else error.code)
            ) from None

    async def read(self) -> bytes:
        async def receive() -> bytes:
            async with self.read_lock:
                while True:
                    if self.polling is None:
                        self.wake.clear()
                        self.polling = asyncio.create_task(self._poll())
                        self.polling.add_done_callback(observe_late_failure)
                    # The radio removes a record as it answers. If this caller's
                    # deadline passes first, the poll keeps going and its result
                    # stays here for the next read.
                    polling = self.polling
                    await asyncio.wait((polling,))
                    self.polling = None
                    if polling.cancelled():
                        raise RadioTransportError("closed")
                    payload = polling.result()
                    if len(payload) > MAX_PAYLOAD:
                        raise RadioTransportError("invalid_payload")
                    if payload:
                        return payload
                    # Empty is not EOF. Limit polling even on a quiet radio.
                    try:
                        async with asyncio.timeout(self.poll_interval):
                            await self.wake.wait()
                    except TimeoutError:
                        pass

        return await self.operation(receive, "read", measure_slow=False)

    async def write(self, payload: bytes) -> None:
        if not 1 <= len(payload) <= MAX_PAYLOAD:
            raise RadioTransportError("invalid_payload")

        async def send() -> None:
            async with self.gatt_lock:
                # A protobuf is one characteristic value, never guessed MTU chunks.
                await self._client().write_gatt_char(TORADIO_UUID, payload, response=True)

        try:
            await self.operation(send, "write")
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        self.closed = True
        self.disconnected.set()
        self.wake.set()
        try:
            if self.client is not None:
                await self.cleanup(self.client.disconnect)
        finally:
            # A poll that failed closes this link itself and must finish reporting.
            if self.polling is not None and self.polling is not asyncio.current_task():
                self.polling.cancel()


async def _serial_stream(settings: LinkSettings) -> _SerialStream:
    return _SerialStream(
        await open_port_in_thread(open_serial_port, settings.endpoint, settings.baudrate)
    )


@asynccontextmanager
async def open_link(
    settings: LinkSettings,
    *,
    ble_client_factory: BleClientFactory | None = None,
    ble_recovery_allowed: Callable[[], bool] | None = None,
) -> AsyncGenerator[RadioLink]:
    """Connect only to the explicit endpoint; reconnect belongs to the supervisor.

    Pass ble_recovery_allowed only for a Bluetooth device the host reserves for
    BunnyUI. While it returns true, each open may end one existing connection to
    that device. None always refuses a connected device. An injected factory
    ignores it.
    """
    link: RadioLink
    if settings.transport == "ble":
        factory: BleClientFactory = _ble_client
        if ble_client_factory is not None:
            factory = ble_client_factory
        elif ble_recovery_allowed is not None:
            factory = partial(_ble_client, recovery_allowed=ble_recovery_allowed)
        ble = BleRadioLink(settings.operation_timeout_seconds)
        await ble.connect(settings.endpoint, factory)
        link = ble
    else:
        health = LinkOperations(settings.operation_timeout_seconds)

        async def stream() -> ByteStream:
            if settings.transport == "serial":
                return await _serial_stream(settings)
            reader, writer = await asyncio.open_connection(settings.endpoint, settings.port)
            return TcpByteStream(reader, writer)

        connected = await health.operation(stream, "connect")
        link = StreamRadioLink(
            connected,
            settings.operation_timeout_seconds,
            initial_health=health.health,
            startup_errors=SERIAL_FRAMING_ERRORS if settings.transport == "serial" else 4096,
            max_errors=SERIAL_FRAMING_ERRORS if settings.transport == "serial" else 64,
        )
    try:
        yield link
    finally:
        await link.close()
