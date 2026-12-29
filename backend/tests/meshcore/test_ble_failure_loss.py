"""A failing Bluetooth open or write accounts for every whole notification nobody could read."""

import asyncio
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import WorkReceipt, utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime import meshcore_source
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui_meshcore.session import APP_START, CONTACTS_REQUEST, DEVICE_QUERY
from bunnyui_meshcore.transport import (
    MAX_PENDING_NOTIFICATIONS,
    UART_RX_UUID,
    UART_TX_UUID,
    BleClient,
    BleLink,
)
from bunnyui_radio_io.errors import TransportError
from sqlalchemy.engine import URL

KEY = "a1" * 32
ADDRESS = "AA:BB:CC:DD:EE:01"
EPOCH = "synthetic-epoch"
NOTIFICATIONS = 300
OPENING_NOTIFICATIONS = 3

DEVICE_INFO = b"\x0d\x0e\xaf\x28" + bytes(4 + 12 + 40) + b"v1.19.0".ljust(20, b"\0") + b"\0\0"
SELF_INFO = b"\x05\x01\x16\x16" + bytes.fromhex(KEY) + bytes(20) + b"\x07\x05" + b"Base"
ANSWERS = {
    DEVICE_QUERY: (DEVICE_INFO,),
    APP_START: (SELF_INFO,),
    # An empty contact list is complete, so it does not defer the next probe.
    CONTACTS_REQUEST: (b"\x02" + bytes(4), b"\x04" + bytes(4)),
}


def packet_log(number: int) -> bytes:
    return b"\x88\xf3\xa5\x09\x00" + number.to_bytes(2, "little") + b"opaque"


class StallingUart:
    """Answer local reads, then stall one write while whole notifications keep arriving."""

    def __init__(self, request: bytes, occurrence: int, *, stall_close: bool = False) -> None:
        self.request, self.occurrence, self.stall_close = request, occurrence, stall_close
        self.is_connected = False
        self.notify: Callable[[object, bytearray], None] = lambda _source, _payload: None
        self.writes: list[bytes] = []
        self.stalled = asyncio.Event()
        self.close_count = 0

    async def factory(self, endpoint: str, _disconnected: Callable[[object], None]) -> BleClient:
        assert endpoint == ADDRESS
        return self

    async def connect(self) -> None:
        self.is_connected = True

    async def disconnect(self) -> None:
        self.close_count += 1
        self.is_connected = False
        # A notification during cleanup belongs to a session that already ended.
        self.receive(packet_log(NOTIFICATIONS))
        if self.stall_close:
            await asyncio.Event().wait()

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert characteristic == UART_TX_UUID
        self.notify = callback

    def receive(self, payload: bytes) -> None:
        self.notify(object(), bytearray(payload))

    async def write_gatt_char(self, characteristic: str, data: bytes, *, response: bool) -> None:
        assert characteristic == UART_RX_UUID and response is True
        self.writes.append(data)
        if data == self.request and self.writes.count(data) == self.occurrence:
            for number in range(NOTIFICATIONS):
                self.receive(packet_log(number))
            self.stalled.set()
            await asyncio.Event().wait()
        for answer in ANSWERS[data]:
            self.receive(answer)


class UnfinishedOpen(StallingUart):
    """Deliver whole notifications while subscribing, and never finish the subscription."""

    def __init__(self, *, fails: bool, stall_close: bool) -> None:
        super().__init__(b"unused", 1, stall_close=stall_close)
        self.fails = fails
        self.notified_at: datetime | None = None

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        await super().start_notify(characteristic, callback)
        self.notified_at = utc_now()
        for number in range(OPENING_NOTIFICATIONS):
            self.receive(packet_log(number))
        self.stalled.set()
        if self.fails:
            # The event loop has not accepted these notifications yet.
            raise RuntimeError("fictional subscription failure")
        await asyncio.Event().wait()


class Admissions:
    def __init__(self) -> None:
        self.items: list[IngestionDelivery] = []

    def append(self, delivery: IngestionDelivery) -> WorkReceipt:
        self.items.append(delivery)
        return WorkReceipt(delivery.receipt_id)


class Status:
    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        return True

    def submit_gap(self, payload: dict[str, Any]) -> bool:
        return True


def collector(directory: Path) -> tuple[MeshCoreCollector, Admissions]:
    settings = MeshCoreSettings(
        "Fictional radio",
        "fictional-network",
        "companion",
        "ble",
        ADDRESS,
        KEY,
        enabled=True,
        operation_timeout_seconds=2,
        handshake_timeout_seconds=15,
    )
    worker = MeshCoreCollector(
        Database(URL.create("postgresql+psycopg", host="127.0.0.1")),
        RuntimeSource("synthetic-ble", 1, 1, "bunny-ui-fixture", settings, None, (), EPOCH),
        ObservationSpool(directory / "spool", epoch=EPOCH),
        fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
    )
    admissions = Admissions()
    worker.runtime, worker.ingestion = Status(), admissions
    return worker, admissions


def assert_every_notification_is_accounted(
    worker: MeshCoreCollector, admissions: Admissions
) -> None:
    delivered = sum(item.observation.ingest_class == "live" for item in admissions.items)
    assert delivered == worker.health.traffic_received
    assert delivered + int(worker.transport_dropped) == NOTIFICATIONS
    assert worker.local_dropped == 0 and worker.health.dropped == worker.transport_dropped
    (gap,) = worker.spool.gaps()
    assert (gap["reason"], gap["count"]) == ("transport_limited", NOTIFICATIONS - delivered)
    assert gap["since"] < gap["until"]


@pytest.mark.parametrize(
    ("request_bytes", "occurrence"),
    [
        # No read is outstanding right after a frame was consumed.
        (CONTACTS_REQUEST, 1),
        # A later probe overlaps a read, which completes while the write is stalled.
        (DEVICE_QUERY, 2),
    ],
    ids=["queued-and-overflowed", "completed-read"],
)
def test_timed_out_write_records_one_loss_for_all_unread_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_bytes: bytes, occurrence: int
) -> None:
    async def scenario() -> None:
        client = StallingUart(request_bytes, occurrence)
        monkeypatch.setattr("bunnyui_meshcore.transport.ble_client", client.factory)
        monkeypatch.setattr(meshcore_source, "PROBE_INTERVAL_SECONDS", 0.1)
        worker, admissions = collector(tmp_path)
        await asyncio.wait_for(worker.run(asyncio.Event(), lambda: None), 20)
        assert client.stalled.is_set() and client.close_count == 1
        assert worker.transport_state == "upstream_unavailable"
        assert worker.health.code == "write_timeout"
        assert worker.health.slow_operations >= 1
        assert_every_notification_is_accounted(worker, admissions)

    asyncio.run(scenario())


def test_stopping_during_a_stalled_write_and_close_keeps_the_same_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        client = StallingUart(CONTACTS_REQUEST, 1, stall_close=True)
        monkeypatch.setattr("bunnyui_meshcore.transport.ble_client", client.factory)
        worker, admissions = collector(tmp_path)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop, lambda: None))
        await asyncio.wait_for(client.stalled.wait(), 10)
        # Let the event loop accept the notifications that already arrived.
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, 10)
        assert client.close_count == 1 and worker.transport_state == "stopped"
        assert_every_notification_is_accounted(worker, admissions)

    asyncio.run(scenario())


@pytest.mark.parametrize("stall_close", [False, True], ids=["closes", "stalls-closing"])
@pytest.mark.parametrize(
    ("ending", "code"),
    [
        ("timeout", "connect_timeout"),
        ("failure", "connect_failed"),
        ("stop", None),
        ("cancellation", None),
    ],
)
def test_unfinished_open_records_one_loss_for_the_notifications_it_received(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
    code: str | None,
    stall_close: bool,
) -> None:
    async def scenario() -> None:
        client = UnfinishedOpen(fails=ending == "failure", stall_close=stall_close)
        monkeypatch.setattr("bunnyui_meshcore.transport.ble_client", client.factory)
        worker, admissions = collector(tmp_path)
        stop, before = asyncio.Event(), utc_now()
        task = asyncio.create_task(
            worker.receive(stop) if ending == "cancellation" else worker.run(stop, lambda: None)
        )
        await asyncio.wait_for(client.stalled.wait(), 10)
        if ending == "stop":
            stop.set()
        elif ending == "cancellation":
            task.cancel()
        done, _ = await asyncio.wait((task,), timeout=15)
        assert done == {task} and task.cancelled() is (ending == "cancellation")
        assert client.close_count == 1 and client.writes == []
        assert worker.health.code == code and worker.health.radio_verified_at is None
        # A callback after the failure belongs to no session.
        client.receive(packet_log(0))
        await asyncio.sleep(0)
        await worker.flush_losses()
        (gap,) = worker.spool.gaps()
        assert (gap["reason"], gap["count"]) == ("transport_limited", OPENING_NOTIFICATIONS)
        assert worker.losses == {}
        assert worker.transport_dropped == OPENING_NOTIFICATIONS and worker.local_dropped == 0
        assert worker.queue.empty() and admissions.items == []
        # The interval starts with the attempt, before the first notification.
        since, until = (datetime.fromisoformat(gap[edge]) for edge in ("since", "until"))
        assert client.notified_at is not None
        assert before <= since <= client.notified_at <= until

    asyncio.run(scenario())


def test_closing_counts_queued_frames_once_and_ignores_later_callbacks() -> None:
    async def scenario() -> None:
        client = StallingUart(b"unused", 1)
        link = BleLink(1)
        await link.connect(ADDRESS, client.factory)
        for number in range(MAX_PENDING_NOTIFICATIONS + 2):
            client.receive(packet_log(number))
        await asyncio.sleep(0)
        assert await link.read() == packet_log(0)
        assert link.health.dropped_frames == 2
        for _ in range(2):
            await link.close()
            client.receive(packet_log(0))
            await asyncio.sleep(0)
            assert link.health.dropped_frames == MAX_PENDING_NOTIFICATIONS - 1 + 2
        with pytest.raises(TransportError, match="closed"):
            await link.read()

    asyncio.run(scenario())
