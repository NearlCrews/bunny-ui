"""Bluetooth connection ownership and collector recovery authority, without a radio.

Unreserved and default Bluetooth devices never receive a recovery Disconnect
because BlueZ does not identify the program using a connection. Explicit host
reservation grants operational recovery authority only while the collector is
running and supervisor admission remains valid.
"""

import asyncio
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Self
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.runtime import direct_source, source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_providers import SourceCollectorContext, default_source_providers
from bunnyui.runtime.source_supervisor import ADMISSION_LEASE_SECONDS, AdmissionGate
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import Database
from bunnyui_meshtastic_direct.transport import (
    FROMNUM_UUID,
    FROMRADIO_UUID,
    TORADIO_UUID,
    RadioLink,
    RadioTransportError,
    open_link,
)
from dbus_fast import BusType, Message, MessageType, Variant
from sqlalchemy.engine import URL

ADDRESS = "AA:BB:CC:DD:EE:01"
DEVICE_PATH = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01"
RECORD = b"fictional-radio-record"
SETTINGS = DirectSettings("Fictional BLE", "fictional", "ble", ADDRESS, "!00000001")


class FakeBlueZ:
    """Registry state that outlives its clients, as the real daemon's does."""

    def __init__(self) -> None:
        self.connected = False
        self.notifying = False
        self.refuse_connect = False
        self.requests: list[str | None] = []
        self.clients: list[FakeBleakClient] = []

    def objects(self) -> dict[str, dict[str, dict[str, Variant]]]:
        return {
            "/org/bluez/hci0": {"org.bluez.Adapter1": {"Address": Variant("s", ADDRESS)}},
            DEVICE_PATH: {
                "org.bluez.Device1": {
                    "Address": Variant("s", ADDRESS),
                    "Connected": Variant("b", self.connected),
                    "Paired": Variant("b", True),
                }
            },
            DEVICE_PATH + "/service0010/char0011": {
                "org.bluez.GattCharacteristic1": {
                    "UUID": Variant("s", FROMNUM_UUID),
                    "Notifying": Variant("b", self.notifying),
                }
            },
        }

    def assert_only_registry_reads(self) -> None:
        """Reject any Disconnect, discovery, or pairing request from our transport."""
        assert self.requests and set(self.requests) == {"GetManagedObjects"}


class FakeBus:
    def __init__(self, bluez: FakeBlueZ, *, bus_type: BusType) -> None:
        assert bus_type == BusType.SYSTEM
        self.bluez = bluez

    async def connect(self) -> Self:
        return self

    async def call(self, message: Message) -> Message:
        # Record first, so a swallowed failure still leaves evidence.
        self.bluez.requests.append(message.member)
        if message.member == "Disconnect":
            self.bluez.connected = False
            return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1)
        return Message(
            message_type=MessageType.METHOD_RETURN,
            reply_serial=1,
            signature="a{oa{sa{sv}}}",
            body=[self.bluez.objects()],
        )

    def disconnect(self) -> None:
        pass


class FakeBleakClient:
    def __init__(
        self,
        bluez: FakeBlueZ,
        device: BLEDevice,
        *,
        disconnected_callback: Callable[[object], None],
        pair: bool,
    ) -> None:
        assert device.address == ADDRESS and pair is False
        self.bluez = bluez
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.disconnects = 0
        bluez.clients.append(self)

    async def connect(self) -> None:
        if self.bluez.refuse_connect:
            raise OSError("fictional connection failure")
        self.bluez.connected = self.is_connected = True

    async def disconnect(self) -> None:
        self.disconnects += 1
        if self.is_connected:
            self.bluez.connected = self.bluez.notifying = self.is_connected = False

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert characteristic == FROMNUM_UUID
        self.bluez.notifying = True

    async def read_gatt_char(self, characteristic: str) -> bytearray:
        assert characteristic == FROMRADIO_UUID
        return bytearray(RECORD)

    async def write_gatt_char(self, characteristic: str, data: bytes, *, response: bool) -> None:
        assert characteristic == TORADIO_UUID and data == b"safe-handshake" and response


@contextmanager
def simulated(bluez: FakeBlueZ) -> Generator[None]:
    with (
        patch("dbus_fast.aio.MessageBus", partial(FakeBus, bluez)),
        patch("bleak.BleakClient", partial(FakeBleakClient, bluez)),
    ):
        yield


async def session() -> str | None:
    """Use one complete link and return its finite failure code, if any."""
    try:
        async with open_link(SETTINGS) as link:
            await link.write(b"safe-handshake")
            assert await link.read() == RECORD
    except RadioTransportError as error:
        return error.code
    return None


@pytest.mark.parametrize("notifying", [False, True])
def test_connection_after_our_recent_session_is_refused_until_it_ends(notifying: bool) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        with simulated(bluez):
            # Our own session on this device, path, and daemon ended moments ago.
            assert await session() is None
            # Another program reconnects. Without a subscription, the registry looks
            # exactly as it would if our own killed collector had left the link open.
            bluez.connected, bluez.notifying = True, notifying
            for _ in range(3):
                assert await session() == "ble_device_in_use"
            assert bluez.connected and bluez.notifying is notifying
            assert len(bluez.clients) == 1
            # The owner disconnects by itself, and an ordinary retry then succeeds.
            bluez.connected = bluez.notifying = False
            assert await session() is None
        assert len(bluez.clients) == 2
        bluez.assert_only_registry_reads()

    asyncio.run(scenario())


def test_failed_connect_is_cleaned_up_and_can_be_retried() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        bluez.refuse_connect = True
        with simulated(bluez):
            assert await session() == "connect_failed"
            bluez.refuse_connect = False
            assert await session() is None
        assert [client.disconnects for client in bluez.clients] == [1, 1]
        assert not bluez.connected
        bluez.assert_only_registry_reads()

    asyncio.run(scenario())


def test_cancelled_session_ends_the_connection_it_opened() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        opened = asyncio.Event()

        async def hold() -> None:
            async with open_link(SETTINGS):
                opened.set()
                await asyncio.Event().wait()

        with simulated(bluez):
            holding = asyncio.create_task(hold())
            async with asyncio.timeout(1):
                await opened.wait()
                assert bluez.connected
                holding.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await holding
        assert not bluez.connected and bluez.clients[0].disconnects == 1
        bluez.assert_only_registry_reads()

    asyncio.run(scenario())


class _CapturingLinkContext:
    def __init__(
        self,
        callback: Callable[[Callable[[], bool] | None], None],
        ble_recovery_allowed: Callable[[], bool] | None,
    ) -> None:
        self._callback = callback
        self._ble_recovery_allowed = ble_recovery_allowed

    async def __aenter__(self) -> RadioLink:
        self._callback(self._ble_recovery_allowed)
        raise RadioTransportError("ble_device_in_use")

    async def __aexit__(self, *_: object) -> None:
        return None


def _ble_runtime_source(endpoint: str = ADDRESS) -> RuntimeSource:
    return RuntimeSource(
        id="source-ble-ownership",
        revision=1,
        generation=1,
        client_id="bunny-ui-source-ble-ownership",
        settings=DirectSettings("Fictional BLE", "fictional", "ble", endpoint, "!00000001"),
        credentials=None,
        channels=(),
        epoch="fictional-epoch",
    )


def test_unreserved_and_non_ble_collectors_pass_no_recovery_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Callable[[], bool] | None] = []

    def capture_open_link(
        _settings: DirectSettings,
        *,
        ble_client_factory: object = None,
        ble_recovery_allowed: Callable[[], bool] | None = None,
    ) -> _CapturingLinkContext:
        del ble_client_factory
        return _CapturingLinkContext(seen.append, ble_recovery_allowed)

    monkeypatch.setattr(direct_source, "open_link", capture_open_link)
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    fingerprinter = HmacObservationFingerprinter(b"o" * 32, "synthetic-ownership")
    try:
        default_ble = DirectCollector(
            database,
            _ble_runtime_source(),
            ObservationSpool(tmp_path / "spool-default", epoch="fictional-epoch"),
            lambda: True,
            fingerprinter=fingerprinter,
        )
        asyncio.run(default_ble.receive(asyncio.Event()))
        assert default_ble.health.code == "ble_device_in_use"
        assert default_ble.transport_state == "upstream_unavailable"

        providers = default_source_providers()
        unreserved_from_provider = providers.create_collector(
            SourceCollectorContext(
                config=Config(
                    database.engine.url,
                    "unused",
                    fixture_mode=False,
                    bluetooth_enabled=True,
                    bluetooth_reserved_addresses=("02:00:00:00:00:99",),
                ),
                database=database,
                source=_ble_runtime_source(ADDRESS.lower()),
                opener=HpkeSecretOpener(MappingPrivateKeys({})),
                spool=ObservationSpool(tmp_path / "spool-unreserved", epoch="fictional-epoch"),
                admission_allowed=lambda: True,
                fingerprinter=fingerprinter,
            )
        )
        assert isinstance(unreserved_from_provider, DirectCollector)
        asyncio.run(unreserved_from_provider.receive(asyncio.Event()))

        tcp_source = RuntimeSource(
            id="source-tcp-ownership",
            revision=1,
            generation=1,
            client_id="bunny-ui-source-tcp-ownership",
            settings=DirectSettings(
                "Fictional TCP", "fictional", "tcp", "gateway.invalid", "!00000001"
            ),
            credentials=None,
            channels=(),
            epoch="fictional-epoch",
        )
        tcp_collector = DirectCollector(
            database,
            tcp_source,
            ObservationSpool(tmp_path / "spool-tcp", epoch="fictional-epoch"),
            lambda: True,
            fingerprinter=fingerprinter,
            bluetooth_reserved=True,
        )
        asyncio.run(tcp_collector.receive(asyncio.Event()))
    finally:
        database.dispose()

    assert seen == [None, None, None]


def test_reserved_ble_collector_evaluates_live_stop_and_admission_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(source_supervisor, "lease_now", lambda: now)
    gate = AdmissionGate()
    gate.set()
    stop = asyncio.Event()
    transitions: list[tuple[str, bool]] = []
    open_calls = 0

    def inspect_authority(ble_recovery_allowed: Callable[[], bool] | None) -> None:
        nonlocal now, open_calls
        open_calls += 1
        assert ble_recovery_allowed is not None
        transitions.append(("initial", ble_recovery_allowed()))
        now += ADMISSION_LEASE_SECONDS + 0.05
        transitions.append(("lease_expired", ble_recovery_allowed()))
        gate.set()
        transitions.append(("lease_renewed", ble_recovery_allowed()))
        gate.clear()
        transitions.append(("admission_cleared", ble_recovery_allowed()))
        gate.set()
        transitions.append(("admission_restored", ble_recovery_allowed()))
        stop.set()
        transitions.append(("stop_set", ble_recovery_allowed()))

    def capture_open_link(
        _settings: DirectSettings,
        *,
        ble_client_factory: object = None,
        ble_recovery_allowed: Callable[[], bool] | None = None,
    ) -> _CapturingLinkContext:
        del ble_client_factory
        return _CapturingLinkContext(inspect_authority, ble_recovery_allowed)

    monkeypatch.setattr(direct_source, "open_link", capture_open_link)
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    fingerprinter = HmacObservationFingerprinter(b"r" * 32, "synthetic-ownership")
    try:
        providers = default_source_providers()
        collector = providers.create_collector(
            SourceCollectorContext(
                config=Config(
                    database.engine.url,
                    "unused",
                    fixture_mode=False,
                    bluetooth_enabled=True,
                    bluetooth_reserved_addresses=(ADDRESS,),
                ),
                database=database,
                source=_ble_runtime_source(ADDRESS.lower()),
                opener=HpkeSecretOpener(MappingPrivateKeys({})),
                spool=ObservationSpool(tmp_path / "spool-reserved", epoch="fictional-epoch"),
                admission_allowed=gate.is_set,
                fingerprinter=fingerprinter,
            )
        )
        assert isinstance(collector, DirectCollector)
        asyncio.run(collector.receive(stop))
        assert transitions == [
            ("initial", True),
            ("lease_expired", False),
            ("lease_renewed", True),
            ("admission_cleared", False),
            ("admission_restored", True),
            ("stop_set", False),
        ]
        assert open_calls == 1

        gate.clear()
        fresh_stop = asyncio.Event()
        asyncio.run(collector.receive(fresh_stop))
        assert open_calls == 1
        assert collector.health.code == "supervisor_ownership_lost"
    finally:
        database.dispose()
