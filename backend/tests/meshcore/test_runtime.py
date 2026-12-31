"""MeshCore collection through the shared lifecycle, with a scripted link and session."""

import asyncio
import hashlib
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import WorkReceipt, utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime import meshcore_source
from bunnyui.runtime.meshcore_source import CONSOLE_SPACING_SECONDS, MeshCoreCollector
from bunnyui.runtime.observation_collector import QUEUE_CAPACITY
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui_meshcore.transport import LinkHealth, MeshCoreLink
from bunnyui_radio_io.errors import TransportError
from sqlalchemy.engine import URL

KEY = "a1" * 32
SOURCE, EPOCH = "synthetic-meshcore", "synthetic-epoch"
START = (b"fictional-device-query", b"fictional-app-start")
PROBE = (b"fictional-probe",)
CONTACTS = b"\x04"
PRIVATE = "fictional private radio text"


class Clock:
    """Advance collector policy time while asyncio keeps real time."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset


class ScriptedLink:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[bytes | TransportError] = asyncio.Queue()
        self.writes: list[bytes] = []
        self.written_at: list[float] = []
        self.health = LinkHealth()
        self.opened = self.closed = 0

    async def read(self) -> bytes:
        item = await self.incoming.get()
        if isinstance(item, TransportError):
            raise item
        return item

    async def write(self, payload: bytes) -> None:
        self.writes.append(payload)
        self.written_at.append(time.monotonic())

    async def close(self) -> None:
        self.closed += 1

    def receive(self, *payloads: bytes) -> None:
        for payload in payloads:
            self.incoming.put_nowait(payload)


class CodedError(Exception):
    def __init__(self, code: object) -> None:
        self.code = code
        super().__init__(PRIVATE)


def observation(ingest_class: str, at: datetime, body: bytes = b"fictional") -> MeshObservation:
    return MeshObservation(
        received_at=at,
        native_sender=None,
        native_destination=None,
        packet_id=0,
        gateway_id=None,
        channel=None,
        packet_type="advert",
        port=None,
        decode_state="decoded_by_radio",
        authenticity="unverified",
        ingest_class=ingest_class,
        via_mqtt=False,
        hop_start=0,
        hop_limit=0,
        rssi_dbm=None,
        snr_db=None,
        fingerprint=hashlib.sha256(body).hexdigest(),
        fingerprint_kind="decoded_payload",
        connection="tcp",
        protocol="meshcore",
        sender_key=KEY,
        gateway_key=KEY,
    )


class ScriptedSession:
    """Follow the agreed session contract, driven by readable fictional payloads."""

    def __init__(self, *arguments: str) -> None:
        self.arguments = arguments
        self.ready = False
        self.public_key: str | None = None
        self.firmware: str | None = None
        self.firmware_reported_at: datetime | None = None
        self.board = self.role = None
        self.outstanding = 0
        self.last_reason: str | None = None
        self.liveness_sequence = 0
        self.invalid_records = self.startup_dropped = self.packet_log_records_seen = 0
        self.startup_loss: tuple[datetime, datetime] | None = None
        self.contact_state, self.contact_records = "complete", 0
        self.listing_contacts = False
        self.buffered: list[MeshObservation] = []

    def start(self) -> tuple[bytes, ...]:
        return START

    def retry_start(self) -> tuple[bytes, ...]:
        return START

    def follow_up(self) -> tuple[bytes, ...]:
        return ()

    def probe(self) -> tuple[bytes, ...]:
        return PROBE

    def contacts_request(self) -> bytes:
        return CONTACTS

    def close(self) -> None:
        self.buffered.clear()

    async def consume(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        if payload == b"verify":
            self.public_key, self.firmware, self.ready = KEY, "1.19.0", True
            self.firmware_reported_at = at
            self.liveness_sequence += 1
            released, self.buffered = tuple(self.buffered), []
            return released
        if payload == b"mismatch":
            raise CodedError("radio_identity_mismatch")
        if payload == b"private":
            raise ValueError(PRIVATE)
        if payload == b"private-code":
            raise CodedError(PRIVATE)
        if payload == b"forget":
            self.ready = False
            return ()
        if payload == b"unverified":
            return (observation("live", at),)
        kind = {b"contact": "device_cache", b"status": "local_report"}.get(payload, "live")
        value = observation(kind, at, payload)
        if not self.ready:
            self.buffered.append(value)
            return ()
        return (value,)


class Admissions:
    def __init__(self) -> None:
        self.items: list[IngestionDelivery] = []

    def append(self, delivery: IngestionDelivery) -> WorkReceipt:
        self.items.append(delivery)
        return WorkReceipt(delivery.receipt_id)


class Status:
    def __init__(self) -> None:
        self.reports: list[SourceHealth] = []

    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        self.reports.append(health)
        return True

    def submit_gap(self, payload: dict[str, Any]) -> bool:
        return True


@dataclass
class Harness:
    directory: Path
    database: Database
    link: ScriptedLink = field(default_factory=ScriptedLink)
    clock: Clock = field(default_factory=Clock)
    status: Status = field(default_factory=Status)
    admissions: Admissions = field(default_factory=Admissions)

    def collector(
        self, allowed: Callable[[], bool] = lambda: True, **changes: Any
    ) -> MeshCoreCollector:
        values: dict[str, Any] = {
            "name": "Fictional radio",
            "network_id": "fictional-network",
            "source_type": "companion",
            "transport": "tcp",
            "endpoint": "gateway.invalid",
            "expected_public_key": KEY,
            "enabled": True,
            "operation_timeout_seconds": 2,
            "handshake_timeout_seconds": 15,
            **changes,
        }
        worker = MeshCoreCollector(
            self.database,
            RuntimeSource(
                SOURCE, 1, 1, "bunny-ui-fixture", MeshCoreSettings(**values), None, (), EPOCH
            ),
            ObservationSpool(self.directory / "spool", epoch=EPOCH),
            allowed,
            fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
        )
        worker.runtime, worker.ingestion = self.status, self.admissions
        return worker


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    result = Harness(tmp_path, Database(URL.create("postgresql+psycopg", host="127.0.0.1")))

    @asynccontextmanager
    async def open_link(
        _settings: MeshCoreSettings,
        *,
        ble_recovery_allowed: Callable[[], bool] | None = None,
        ble_open_failed: Callable[[LinkHealth], None] | None = None,
    ) -> AsyncGenerator[MeshCoreLink]:
        assert ble_recovery_allowed is None
        result.link.opened += 1
        try:
            yield result.link
        finally:
            await result.link.close()

    monkeypatch.setattr(meshcore_source, "open_link", open_link)
    monkeypatch.setattr(meshcore_source, "CompanionSession", ScriptedSession)
    monkeypatch.setattr(meshcore_source, "RepeaterSession", ScriptedSession)
    monkeypatch.setattr(meshcore_source, "time", result.clock)
    return result


async def eventually(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def receiving(worker: MeshCoreCollector) -> AsyncGenerator[asyncio.Task[None]]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.receive(stop))
    try:
        yield task
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)


def test_companion_verifies_before_publishing_and_requests_contacts_once(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(meshcore_source, "PROBE_INTERVAL_SECONDS", 0.01)

    async def scenario() -> None:
        worker = harness.collector()
        async with receiving(worker):
            harness.link.receive(b"early packet")
            await eventually(lambda: harness.link.incoming.empty())
            assert harness.link.writes == list(START)
            assert worker.transport_state == "handshake" and worker.queue.empty()
            assert worker.health.radio_verified_at is None

            harness.link.receive(b"verify", b"packet", b"contact")
            await eventually(lambda: worker.queue.qsize() == 3)
            await eventually(lambda: harness.link.writes[len(START) :] == [CONTACTS, *PROBE])
            first = worker.health.radio_verified_at
            assert first is not None and worker.transport_state == "connected"
            assert worker.health.radio_node_id == "meshcore:" + KEY
            assert worker.health.radio_firmware == "1.19.0"

            # Each answer schedules the next probe, but contacts are not read again.
            harness.link.receive(b"verify")
            await eventually(lambda: harness.link.writes.count(PROBE[0]) == 2)
            verified = worker.health.radio_verified_at
            assert verified is not None and verified > first
            assert worker.health.probe_duration_seconds is not None
            assert harness.link.writes.count(CONTACTS) == 1
        assert harness.link.closed == 1 and worker.transport_state == "stopped"
        queued = [worker.queue.get_nowait().observation for _ in range(3)]
        assert [item.ingest_class for item in queued] == ["live", "live", "device_cache"]
        # Only a keyed identity crosses the shared privacy boundary.
        assert all(item.fingerprint_kind.startswith("decoded_payload.hmac") for item in queued)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("payloads", "code"),
    [
        ([b"mismatch"], "radio_identity_mismatch"),
        ([b"private"], "radio_session_failed"),
        ([b"private-code"], "radio_session_failed"),
        ([b"unverified"], "radio_verification_lost"),
        ([b"verify", b"forget"], "radio_verification_lost"),
    ],
)
def test_session_failure_is_finite_and_publishes_nothing(
    harness: Harness, payloads: list[bytes], code: str
) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        async with receiving(worker) as task:
            harness.link.receive(*payloads)
            await asyncio.wait_for(asyncio.shield(task), 5)
            assert worker.transport_state == "upstream_unavailable"
        assert worker.health.code == code and worker.health.failure_detected_at is not None
        assert PRIVATE not in repr(worker.health)
        assert worker.queue.empty() and harness.link.closed == 1

    asyncio.run(scenario())


def test_unanswered_handshake_and_probe_expire_despite_other_frames(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def expire(worker: MeshCoreCollector, task: asyncio.Task[None]) -> None:
        # Quiet reads and unrelated packets are not evidence of a live radio.
        harness.link.incoming.put_nowait(TransportError("read_timeout"))
        harness.link.receive(b"packet")
        await eventually(lambda: harness.link.incoming.empty())
        assert not task.done()
        harness.clock.offset += 16
        await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == "radio_probe_timeout"

    async def scenario() -> None:
        silent = harness.collector()
        async with receiving(silent) as task:
            await eventually(lambda: harness.link.writes == list(START))
            await expire(silent, task)
        assert silent.queue.empty() and silent.health.radio_verified_at is None

        harness.link.writes.clear()
        monkeypatch.setattr(meshcore_source, "PROBE_INTERVAL_SECONDS", 0.01)
        worker = harness.collector()
        async with receiving(worker) as task:
            harness.link.receive(b"verify")
            await eventually(lambda: PROBE[0] in harness.link.writes)
            verified = worker.health.radio_verified_at
            await expire(worker, task)
        assert verified is not None and worker.health.radio_verified_at == verified
        assert not worker.health.probe_active and worker.queue.qsize() == 1

    asyncio.run(scenario())


def test_repeater_modes_do_not_claim_traffic_they_have_not_observed(harness: Harness) -> None:
    async def scenario() -> None:
        status = harness.collector(source_type="repeater_status")
        async with receiving(status):
            harness.link.receive(b"verify", b"status")
            await eventually(lambda: status.health.code == "status_only")
            assert status.transport_state == "connected"
            assert "does not collect packet traffic" in status.health.note
        assert CONTACTS not in harness.link.writes

        log = harness.collector(source_type="repeater_log")
        async with receiving(log):
            harness.link.receive(b"verify", b"status")
            await eventually(lambda: log.health.code == "packet_log_unobserved")
            harness.link.receive(b"packet")
            await eventually(lambda: log.queue.qsize() == 2)
            await eventually(lambda: log.health.code is None)

    asyncio.run(scenario())


def test_console_commands_are_spaced_but_companion_frames_are_not(harness: Harness) -> None:
    async def scenario() -> None:
        for source_type, spaced in (("repeater_log", True), ("companion", False)):
            harness.link.writes.clear()
            harness.link.written_at.clear()
            async with receiving(harness.collector(source_type=source_type)):
                await eventually(lambda: harness.link.writes == list(START))
            first, second = harness.link.written_at
            assert (second - first >= CONSOLE_SPACING_SECONDS) is spaced

    asyncio.run(scenario())


def test_only_an_unanswered_serial_start_is_repeated_within_its_deadline(
    harness: Harness,
) -> None:
    async def scenario() -> None:
        serial = harness.collector(transport="serial", endpoint="/dev/fictional")
        async with receiving(serial) as task:
            for attempts in (1, 2, 3):
                expected = list(START) * attempts
                await eventually(lambda expected=expected: harness.link.writes == expected)
                harness.clock.offset += 2
            await asyncio.sleep(0.7)
            assert harness.link.writes == list(START) * 3
            harness.clock.offset += 10
            await asyncio.wait_for(asyncio.shield(task), 5)
            assert serial.health.code == "radio_probe_timeout"

        harness.link.writes.clear()
        async with receiving(harness.collector()):
            await eventually(lambda: harness.link.writes == list(START))
            harness.clock.offset += 5
            await asyncio.sleep(0.7)
            assert harness.link.writes == list(START)

    asyncio.run(scenario())


def test_transport_pressure_and_ingress_limits_are_counted_losses(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector(ingress_per_second=1)
        async with receiving(worker):
            harness.link.receive(b"verify", b"packet one", b"packet two", b"contact", b"contact")
            # Stored contacts are not receptions, so they never use the ingress limit.
            await eventually(lambda: worker.queue.qsize() == 3)
            assert int(worker.transport_dropped) == 1
            harness.link.health = LinkHealth(slow_operations=1, dropped_frames=3)
            await eventually(lambda: int(worker.transport_dropped) == 4)
            await eventually(lambda: worker.health.code == "transport_slow")
            assert worker.losses["transport_limited"][2] == 4
            await worker.report()
            assert worker.health.state == "limited" and worker.health.dropped == 4
            await worker.flush_losses()
            (gap,) = worker.spool.gaps()
            assert gap["reason"] == "transport_limited" and gap["count"] == 4

    asyncio.run(scenario())


def test_large_contact_list_leaves_queue_space_for_live_packets(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        async with receiving(worker):
            harness.link.receive(b"verify", *([b"contact"] * QUEUE_CAPACITY), b"packet")
            reserve = meshcore_source.STORED_QUEUE_RESERVE
            await eventually(lambda: worker.queue.qsize() == QUEUE_CAPACITY - reserve + 1)
            assert worker.transport_dropped == reserve and worker.local_dropped == 0
            assert set(worker.losses) == {"snapshot_queue_limited"}

    asyncio.run(scenario())


def test_collection_without_ownership_never_opens_or_keeps_a_radio(harness: Harness) -> None:
    async def scenario() -> None:
        denied = harness.collector(lambda: False)
        await denied.receive(asyncio.Event())
        assert denied.health.code == "supervisor_ownership_lost" and harness.link.opened == 0

        allowed = [True]
        worker = harness.collector(lambda: allowed[0])
        task = asyncio.create_task(worker.run(asyncio.Event(), lambda: None))
        harness.link.receive(b"verify")
        await eventually(lambda: worker.transport_state == "connected")
        allowed[0] = False
        await asyncio.wait_for(task, 5)
        assert worker.health.code == "supervisor_ownership_lost"
        assert harness.link.opened == harness.link.closed == 1

    asyncio.run(scenario())


def test_shared_spool_admits_each_reception_and_reports_a_final_state(harness: Harness) -> None:
    async def scenario() -> None:
        worker, stop = harness.collector(), asyncio.Event()
        beats: list[str] = []
        task = asyncio.create_task(worker.run(stop, lambda: beats.append(worker.transport_state)))
        harness.link.receive(b"verify", b"packet", b"packet", b"contact")
        await eventually(lambda: len(harness.admissions.items) == 3)
        await eventually(lambda: "connected" in beats)
        stop.set()
        await asyncio.wait_for(task, 8)
        assert worker.spool.stats(SOURCE).records == 0 and worker.spool.gaps() == ()

    before = utc_now()
    asyncio.run(scenario())
    items = harness.admissions.items
    assert len({item.receipt_id for item in items}) == 3
    # Two identical receptions remain two receptions of one keyed payload.
    assert items[0].observation.fingerprint == items[1].observation.fingerprint
    assert {item.observation.protocol for item in items} == {"meshcore"}
    assert all(item.observation.received_at >= before for item in items)
    assert harness.status.reports[-1].state == "stopped"
