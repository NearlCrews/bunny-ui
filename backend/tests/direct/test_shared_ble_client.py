"""One client of the shared Bluetooth contract completes a session for either protocol."""

import asyncio
from collections.abc import Callable

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui_meshcore import transport as meshcore_transport
from bunnyui_meshtastic_direct import transport as direct_transport
from bunnyui_radio_io import BleClient

ADDRESS = "AA:BB:CC:DD:EE:01"
RECORD = b"fictional-record"


class RecordingClient:
    """Record every operation in order, and answer each read with one record."""

    def __init__(self) -> None:
        self.is_connected = False
        self.calls: list[str] = []
        self.notify: Callable[[object, bytearray], None] = lambda _source, _payload: None

    async def connect(self) -> None:
        self.calls.append("connect")
        self.is_connected = True

    async def disconnect(self) -> None:
        self.calls.append("disconnect")
        self.is_connected = False

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        self.calls.append(f"notify {characteristic}")
        self.notify = callback

    async def read_gatt_char(self, characteristic: str) -> bytearray:
        self.calls.append(f"read {characteristic}")
        return bytearray(RECORD)

    async def write_gatt_char(self, characteristic: str, data: bytes, *, response: bool) -> None:
        assert data == b"request" and response is True
        self.calls.append(f"write {characteristic}")

    async def factory(self, endpoint: str, _disconnected: Callable[[object], None]) -> BleClient:
        assert endpoint == ADDRESS
        return self


def test_meshtastic_session_polls_and_then_disconnects_once() -> None:
    async def scenario() -> None:
        client = RecordingClient()
        settings = DirectSettings("Fictional radio", "fictional", "ble", ADDRESS, "!11223344")
        async with direct_transport.open_link(settings, ble_client_factory=client.factory) as link:
            await link.write(b"request")
            assert await link.read() == RECORD
        assert client.calls == [
            "connect",
            f"notify {direct_transport.FROMNUM_UUID}",
            f"write {direct_transport.TORADIO_UUID}",
            f"read {direct_transport.FROMRADIO_UUID}",
            "disconnect",
        ]

    asyncio.run(scenario())


def test_meshcore_session_never_reads_a_value_from_the_same_client() -> None:
    async def scenario() -> None:
        client = RecordingClient()
        settings = MeshCoreSettings(
            "Fictional companion", "fictional", "companion", "ble", ADDRESS, "a1" * 32
        )
        async with meshcore_transport.open_link(
            settings, ble_client_factory=client.factory
        ) as link:
            await link.write(b"request")
            client.notify(object(), bytearray(RECORD))
            assert await link.read() == RECORD
        assert client.calls == [
            "connect",
            f"notify {meshcore_transport.UART_TX_UUID}",
            f"write {meshcore_transport.UART_RX_UUID}",
            "disconnect",
        ]

    asyncio.run(scenario())
