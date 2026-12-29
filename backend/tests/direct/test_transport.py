"""Synthetic GATT clients, loopback gateways, and owned POSIX pseudo terminals."""

import asyncio
import os
import pty
import threading
from collections import deque
from collections.abc import Callable
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui_meshtastic_direct.framing import MAX_PAYLOAD, frame
from bunnyui_meshtastic_direct.transport import (
    FROMNUM_UUID,
    FROMRADIO_UUID,
    TORADIO_UUID,
    BleClient,
    BleRadioLink,
    RadioTransportError,
    StreamRadioLink,
    TcpByteStream,
    open_link,
)


class FakeBleClient:
    def __init__(self) -> None:
        self.is_connected = False
        self.disconnected: Callable[[object], None] = lambda _: None
        self.notification: Callable[[object, bytearray], None] = lambda _c, _p: None
        self.records: deque[bytes] = deque()
        self.writes: list[bytes] = []
        self.delay = 0.0
        self.stall_read = False
        self.stall_write = False
        self.stall_close = False
        self.reads = 0
        self.active = 0
        self.maximum_active = 0
        self.read_started = asyncio.Event()
        self.close_count = 0
        self.connect_count = 0

    async def connect(self) -> None:
        self.connect_count += 1
        self.is_connected = True

    async def disconnect(self) -> None:
        self.close_count += 1
        self.is_connected = False
        if self.stall_close:
            await asyncio.Event().wait()

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert characteristic == FROMNUM_UUID
        self.notification = callback

    async def read_gatt_char(self, characteristic: str) -> bytearray:
        assert characteristic == FROMRADIO_UUID
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        self.reads += 1
        self.read_started.set()
        # A real radio removes the record when it answers, before the client has it.
        record = self.records.popleft() if self.records else b""
        try:
            if self.stall_read:
                await asyncio.Event().wait()
            await asyncio.sleep(self.delay)
            return bytearray(record)
        finally:
            self.active -= 1

    async def write_gatt_char(self, characteristic: str, data: bytes, *, response: bool) -> None:
        assert characteristic == TORADIO_UUID and response is True
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        try:
            if self.stall_write:
                await asyncio.Event().wait()
            await asyncio.sleep(self.delay)
            self.writes.append(data)
        finally:
            self.active -= 1

    async def factory(self, _endpoint: str, disconnected: Callable[[object], None]) -> BleClient:
        self.disconnected = disconnected
        return self

    def lose_connection(self) -> None:
        self.is_connected = False
        self.disconnected(self)


async def connected(client: FakeBleClient, timeout: float = 0.1) -> BleRadioLink:
    link = BleRadioLink(timeout, poll_interval=0.01)
    await link.connect("AA:BB:CC:DD:EE:01", client.factory)
    return link


def test_ble_empty_and_missed_notifications_poll_without_spinning() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        link = await connected(client)
        reading = asyncio.create_task(link.read())
        await client.read_started.wait()
        await asyncio.sleep(0.025)
        client.records.extend([b"fictional-one", b"fictional-two"])
        assert await reading == b"fictional-one"
        assert await link.read() == b"fictional-two"
        assert 3 <= client.reads <= 8
        assert client.maximum_active == 1
        await link.close()

    asyncio.run(scenario())


def test_ble_delayed_notification_wakes_read_without_overlapping_gatt() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        client.delay = 0.008
        link = await connected(client)
        link.poll_interval = 0.08
        first = asyncio.create_task(link.read())
        second = asyncio.create_task(link.read())
        await client.read_started.wait()
        await asyncio.sleep(0.012)
        client.records.extend([b"one", b"two"])
        client.notification(object(), bytearray(b"hint"))
        await link.write(b"heartbeat")
        assert await first == b"one"
        assert await second == b"two"
        assert client.maximum_active == 1
        await link.close()

    asyncio.run(scenario())


def test_ble_idle_timeout_is_not_disconnect_and_next_read_works() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        link = await connected(client, 0.04)
        with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
            await link.read()
        assert client.is_connected and not link.closed
        assert link.health.timeouts == 1
        client.records.append(b"confirmed-radio-response")
        assert await link.read() == b"confirmed-radio-response"
        await link.close()

    asyncio.run(scenario())


def test_ble_idle_deadline_during_a_gatt_read_keeps_its_record() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        # Each GATT read finishes in time, but a quiet wait can end during one.
        client.delay = 0.12
        link = await connected(client, 0.2)
        reading = asyncio.create_task(link.read())
        await client.read_started.wait()
        # The first poll is empty. Queue a record for the second, which begins
        # at about 0.13 seconds and is still in flight at the 0.2 second deadline.
        client.records.extend([b"removed-by-radio", b"next-record"])
        with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
            await reading
        assert client.reads == 2 and list(client.records) == [b"next-record"]
        assert client.is_connected and not link.closed
        assert await link.read() == b"removed-by-radio"
        assert client.reads == 2
        assert await link.read() == b"next-record"
        assert client.maximum_active == 1
        await link.close()

    asyncio.run(scenario())


def test_ble_cancelled_caller_does_not_cancel_or_lose_an_issued_read() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        client.delay = 0.02
        client.records.append(b"removed-by-radio")
        link = await connected(client, 0.5)
        reading = asyncio.create_task(link.read())
        await client.read_started.wait()
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert client.active == 1 and not client.records
        assert await link.read() == b"removed-by-radio"
        assert client.reads == 1 and client.maximum_active == 1
        await link.close()

    asyncio.run(scenario())


def test_ble_stalled_gatt_read_closes_the_link_instead_of_looking_idle() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        client.stall_read = True
        client.records.append(b"fate-unknown")
        link = await connected(client, 0.04)
        async with asyncio.timeout(1):
            with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
                await link.read()
            with pytest.raises(RadioTransportError, match=r"^read_failed$"):
                await link.read()
            assert link.closed and client.close_count == 1 and client.active == 0
            with pytest.raises(RadioTransportError, match=r"^closed$"):
                await link.read()
            await link.close()
        assert client.reads == 1 and client.close_count == 1

    asyncio.run(scenario())


def test_ble_close_ends_an_issued_read_and_its_waiting_caller() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        client.stall_read = True
        link = await connected(client, 5)
        reading = asyncio.create_task(link.read())
        await client.read_started.wait()
        async with asyncio.timeout(1):
            await link.close()
            with pytest.raises(RadioTransportError, match=r"^closed$"):
                await reading
        assert client.active == 0 and client.close_count == 1

    asyncio.run(scenario())


def test_ble_stalled_write_invalidates_link_and_close_is_bounded() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        client.stall_write = client.stall_close = True
        link = await connected(client, 0.03)
        async with asyncio.timeout(0.2):
            with pytest.raises(RadioTransportError, match=r"^write_timeout$"):
                await link.write(b"safe-handshake")
            await link.close()
        assert client.close_count == 1 and link.closed
        assert link.health.timeouts == 2
        assert not client.writes

    asyncio.run(scenario())


def test_ble_disconnect_wakes_idle_and_fresh_instance_recovers() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        link = await connected(client)
        reading = asyncio.create_task(link.read())
        await client.read_started.wait()
        client.lose_connection()
        with pytest.raises(RadioTransportError, match=r"^disconnected$"):
            await reading
        await link.close()
        replacement = FakeBleClient()
        replacement.records.append(b"fresh-handshake")
        recovered = await connected(replacement)
        assert await recovered.read() == b"fresh-handshake"
        await recovered.close()

    asyncio.run(scenario())


def test_ble_writes_whole_value_and_rejects_oversize_without_chunks() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        link = await connected(client)
        payload = bytes(range(256)) * 2
        await link.write(payload)
        assert client.writes == [payload]
        for invalid in (b"", b"x" * (MAX_PAYLOAD + 1)):
            with pytest.raises(RadioTransportError, match=r"^invalid_payload$"):
                await link.write(invalid)
        assert client.writes == [payload]
        await link.close()

    asyncio.run(scenario())


def test_ble_connect_cancellation_cleans_up_created_client() -> None:
    async def scenario() -> None:
        client = FakeBleClient()

        async def stalled_connect() -> None:
            await asyncio.Event().wait()

        link = BleRadioLink(0.03)
        with (
            patch.object(client, "connect", stalled_connect),
            pytest.raises(RadioTransportError, match=r"^connect_timeout$"),
        ):
            await link.connect("AA:BB:CC:DD:EE:01", client.factory)
        assert client.close_count == 1

    asyncio.run(scenario())


def test_ble_context_uses_only_injected_explicit_device() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        settings = DirectSettings(
            "Fictional BLE", "fictional", "ble", "AA:BB:CC:DD:EE:01", "!00000001"
        )
        async with open_link(settings, ble_client_factory=client.factory) as link:
            await link.write(b"safe-handshake")
        assert client.writes == [b"safe-handshake"] and client.close_count == 1

    asyncio.run(scenario())


def test_injected_ble_factory_never_uses_recovery_authority_or_a_bus() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        settings = DirectSettings(
            "Fictional BLE", "fictional", "ble", "AA:BB:CC:DD:EE:01", "!00000001"
        )

        def unexpected() -> bool:
            raise AssertionError("An injected factory must not consult recovery authority")

        # The fake accepts only the two public arguments, so an extra one would fail.
        with patch("dbus_fast.aio.MessageBus") as bus:
            async with open_link(
                settings, ble_client_factory=client.factory, ble_recovery_allowed=unexpected
            ) as link:
                await link.write(b"safe-handshake")
        assert not bus.called
        assert client.writes == [b"safe-handshake"] and client.close_count == 1

    asyncio.run(scenario())


def test_tcp_gateway_idle_partial_frame_and_reappearance() -> None:
    async def scenario() -> None:
        connections = 0
        release = asyncio.Event()
        finished: list[asyncio.Task[None]] = []

        async def gateway(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal connections
            connections += 1
            try:
                if connections == 1:
                    wire = frame(b"radio-backend-returned")
                    writer.write(wire[:6])
                    await writer.drain()
                    await release.wait()
                    writer.write(wire[6:])
                else:
                    writer.write(frame(b"new-session"))
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            finished.append(asyncio.create_task(gateway(reader, writer)))

        server = await asyncio.start_server(accept, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            link = StreamRadioLink(TcpByteStream(reader, writer), 0.04)
            # The listener remains alive while its simulated Bluetooth backend is absent.
            with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
                await link.read()
            assert not link.closed and link.decoder.buffered_bytes == 6
            release.set()
            assert await link.read() == b"radio-backend-returned"
            await link.close()
            settings = DirectSettings(
                "Fictional gateway", "fictional", "tcp", "127.0.0.1", "!00000001", port=port
            )
            async with open_link(settings) as recovered:
                assert await recovered.read() == b"new-session"
        finally:
            release.set()
            server.close()
            await server.wait_closed()
            await asyncio.gather(*finished)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "partial,code", [(b"", "disconnected"), (b"\x94\xc3\x00\x05x", "invalid_frame")]
)
def test_stream_eof_and_partial_eof_are_finite_errors(partial: bytes, code: str) -> None:
    async def scenario() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(partial)
        reader.feed_eof()

        class Stream:
            async def receive(self) -> bytes:
                return await reader.read(516)

            async def send(self, payload: bytes) -> None:
                pass

            async def close(self) -> None:
                pass

        link = StreamRadioLink(Stream(), 0.03)
        with pytest.raises(RadioTransportError, match=r"^" + code + "$"):
            await link.read()

    asyncio.run(scenario())


def test_serial_owned_pty_fragmentation_write_and_cancel() -> None:
    async def scenario() -> None:
        master, slave = pty.openpty()
        endpoint = os.ttyname(slave)
        os.set_blocking(master, False)
        try:
            settings = DirectSettings("Fictional PTY", "fictional", "serial", endpoint, "!00000001")
            async with open_link(settings) as link:
                wire = b"Fictional startup console\n" * 8 + frame(b"fictional-serial-record")
                reading = asyncio.create_task(link.read())
                for value in wire:
                    os.write(master, bytes([value]))
                    await asyncio.sleep(0)
                assert await reading == b"fictional-serial-record"
                await link.write(b"safe-handshake")
                assert os.read(master, 516) == frame(b"safe-handshake")
                reading = asyncio.create_task(link.read())
                await asyncio.sleep(0)
                reading.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await reading
                os.write(master, frame(b"after-cancel"))
                assert await link.read() == b"after-cancel"
        finally:
            os.close(master)
            os.close(slave)

    asyncio.run(scenario())


def test_backend_exception_text_is_never_public() -> None:
    async def scenario() -> None:
        client = FakeBleClient()

        async def private_error(_characteristic: str) -> bytearray:
            raise OSError("fictional-private-endpoint-and-packet")

        link = await connected(client)
        with (
            patch.object(client, "read_gatt_char", private_error),
            pytest.raises(RadioTransportError) as caught,
        ):
            await link.read()
        assert str(caught.value) == "read_failed" and caught.value.__suppress_context__
        await link.close()

    asyncio.run(scenario())


def test_stream_stalled_write_closes_and_cancelled_read_retains_frame() -> None:
    async def scenario() -> None:
        reader = asyncio.StreamReader()
        closed = False

        class Stream:
            async def receive(self) -> bytes:
                return await reader.read(516)

            async def send(self, payload: bytes) -> None:
                await asyncio.Event().wait()

            async def close(self) -> None:
                nonlocal closed
                closed = True
                reader.feed_eof()

        link = StreamRadioLink(Stream(), 0.03)
        wire = frame(b"not-lost")
        reader.feed_data(wire[:5])
        reading = asyncio.create_task(link.read())
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        reader.feed_data(wire[5:])
        assert await link.read() == b"not-lost"
        with pytest.raises(RadioTransportError, match=r"^write_timeout$"):
            await link.write(b"safe-handshake")
        assert closed and link.closed

    asyncio.run(scenario())


def test_ble_slow_gatt_is_measured_but_quiet_poll_wait_is_not_slow() -> None:
    async def scenario() -> None:
        client = FakeBleClient()
        link = await connected(client, 0.08)
        with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
            await link.read()
        assert link.health.slow_operations == 0
        client.delay = 0.045
        client.records.append(b"slow-gatt")
        assert await link.read() == b"slow-gatt"
        assert link.health.slow_operations == 1
        await link.close()

    asyncio.run(scenario())


def test_cancelled_serial_open_closes_its_late_descriptor() -> None:
    async def scenario() -> None:
        opening = threading.Event()
        release = threading.Event()
        closed = threading.Event()

        class Port:
            def fileno(self) -> int:
                raise AssertionError("Canceled open must not become an active stream")

            def close(self) -> None:
                closed.set()

        def delayed_open(_endpoint: str, _baudrate: int) -> Port:
            opening.set()
            assert release.wait(1)
            return Port()

        settings = DirectSettings(
            "Fictional serial", "fictional", "serial", "/dev/fictional", "!00000001"
        )

        async def use_link() -> None:
            async with open_link(settings):
                raise AssertionError("Canceled open must not yield a link")

        with patch("bunnyui_meshtastic_direct.transport.open_serial_port", delayed_open):
            task = asyncio.create_task(use_link())
            try:
                async with asyncio.timeout(1):
                    while not opening.is_set():
                        await asyncio.sleep(0.001)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
            async with asyncio.timeout(1):
                while not closed.is_set():
                    await asyncio.sleep(0.001)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "matching_devices,connected_state,paired_state,error",
    [
        (0, False, True, "ble_device_unavailable"),
        (1, False, True, None),
        (2, False, True, "ble_device_unavailable"),
        (1, True, True, "ble_device_in_use"),
        (1, True, False, "ble_device_in_use"),
        (1, False, False, "ble_pairing_required"),
        (1, False, None, "ble_pairing_required"),
        (1, None, True, "ble_device_unavailable"),
    ],
)
def test_default_ble_resolution_uses_cached_bluez_device_without_discovery(
    matching_devices: int,
    connected_state: bool | None,
    paired_state: bool | None,
    error: str | None,
) -> None:
    async def scenario() -> None:
        from bleak.backends.device import BLEDevice
        from dbus_fast import BusType, Message, MessageType, Variant

        closed = False
        calls = 0
        client_constructions = 0
        fake_client = FakeBleClient()
        properties = {"Address": Variant("s", "AA:BB:CC:DD:EE:01")}
        for name, value in (("Connected", connected_state), ("Paired", paired_state)):
            if value is not None:
                properties[name] = Variant("b", value)
        objects: dict[str, dict[str, dict[str, Variant]]] = {
            f"/org/bluez/hci{index}/dev_AA_BB_CC_DD_EE_01": {"org.bluez.Device1": properties}
            for index in range(matching_devices)
        }

        class Bus:
            def __init__(self, *, bus_type: BusType) -> None:
                assert bus_type == BusType.SYSTEM

            async def connect(self) -> Bus:
                return self

            async def call(self, message: Message) -> Message:
                nonlocal calls
                calls += 1
                assert message.destination == "org.bluez"
                assert message.interface == "org.freedesktop.DBus.ObjectManager"
                assert message.member == "GetManagedObjects"
                return Message(
                    message_type=MessageType.METHOD_RETURN,
                    reply_serial=1,
                    signature="a{oa{sa{sv}}}",
                    body=[objects],
                )

            def disconnect(self) -> None:
                nonlocal closed
                closed = True

        def client(device: BLEDevice, **options: object) -> FakeBleClient:
            nonlocal client_constructions
            client_constructions += 1
            assert isinstance(device, BLEDevice)
            assert device.address == "AA:BB:CC:DD:EE:01"
            assert options["pair"] is False
            return fake_client

        settings = DirectSettings(
            "Fictional BLE", "fictional", "ble", "AA:BB:CC:DD:EE:01", "!00000001"
        )
        with patch("dbus_fast.aio.MessageBus", Bus), patch("bleak.BleakClient", client):
            if error is None:
                async with open_link(settings) as link:
                    await link.write(b"safe-handshake")
            else:
                with pytest.raises(RadioTransportError) as caught:
                    async with open_link(settings):
                        raise AssertionError("Unknown or ambiguous device must fail closed")
                assert caught.value.code == error
                assert (
                    client_constructions
                    == fake_client.connect_count
                    == fake_client.close_count
                    == 0
                )
        assert closed and calls == 1

    asyncio.run(scenario())
