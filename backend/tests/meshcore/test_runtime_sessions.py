"""Real protocol sessions inside the collector, over scripted links and clocks."""

import asyncio
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime import meshcore_source
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui.storage.source_projection import meshcore_coverage
from bunnyui_meshcore import session
from bunnyui_meshcore.repeater import RepeaterSession
from bunnyui_meshcore.session import MAX_BUFFERED_OBSERVATIONS, CompanionSession, SessionError
from bunnyui_meshcore.transport import LinkHealth, MeshCoreLink
from sqlalchemy.engine import URL

KEY = "a1" * 32
EPOCH = "synthetic-epoch"
BASE = datetime(2026, 12, 24, 12, tzinfo=UTC)

DEVICE_QUERY, APP_START = b"\x16\x03", b"\x01\x03      BunnyUI"
STARTUP = [DEVICE_QUERY, APP_START]
CONTACTS, CONTACTS_END = b"\x04", b"\x04" + bytes(4)
DEVICE_INFO = b"\x0d\x0e\xaf\x28" + bytes(4 + 12 + 40) + b"v1.19.0".ljust(20, b"\0") + b"\0\0"
SELF_INFO = b"\x05\x01\x16\x16" + bytes.fromhex(KEY) + bytes(20) + b"\x07\x05" + b"Base"
COMPANION: dict[bytes, tuple[bytes, ...]] = {
    DEVICE_QUERY: (DEVICE_INFO,),
    APP_START: (SELF_INFO,),
}
# Readable answers from a radio that this source must not accept.
OLD_DEVICE_INFO = DEVICE_INFO.replace(b"v1.19.0", b"v1.17.0")
OTHER_SELF_INFO = SELF_INFO.replace(bytes.fromhex(KEY), b"\xb2" * 32)
OLD_VERSION = b"  -> v1.17.0 (Build: 01-Jan-2025)"

VERSION = b"ver\r"
# Every console answer is an echo of the command and then its reply.
CONSOLE: dict[bytes, tuple[bytes, ...]] = {
    VERSION: (b"ver", b"  -> v1.19.0 (Build: 03-Dec-2026)"),
    b"get public.key\r": (b"get public.key", b"  -> > " + KEY.encode()),
    b"get role\r": (b"get role", b"  -> > repeater"),
    b"get name\r": (b"get name", b"  -> > Hilltop"),
    b"get repeat\r": (b"get repeat", b"  -> > on"),
    b"stats-core\r": (b"stats-core", b'  -> {"battery_mv":4100}'),
    b"stats-radio\r": (b"stats-radio", b'  -> {"noise_floor":-112}'),
    b"stats-packets\r": (b"stats-packets", b'  -> {"recv":9}'),
    b"board\r": (b"board", b"  -> Fictional board"),
}
PACKET = b"\x09\x00opaque"


def packet_log(number: int = 0) -> bytes:
    return b"\x88\xf3\xa5\x09\x00" + number.to_bytes(2, "little") + b"opaque"


def log_line(digits: bytes = PACKET.hex().encode()) -> bytes:
    return b"04:05:06 - 1/2/2020 U RAW: " + digits


def contact_start(count: int) -> bytes:
    return b"\x02" + count.to_bytes(4, "little")


def contact(number: int, *, kind: int = 2) -> bytes:
    return b"".join(
        (
            b"\x03",
            (number + 1).to_bytes(32, "big"),
            bytes([kind, 0, 0xFF]),
            bytes(64),
            b"Fictional".ljust(32, b"\0"),
            bytes(16),
        )
    )


class Clock:
    """Advance collector policy time while asyncio keeps real time."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset


class Wall:
    """Receive time, which a link moves to each frame's scripted arrival."""

    def __init__(self) -> None:
        self.now = BASE

    def __call__(self) -> datetime:
        return self.now


class ScriptedLink:
    """Answer local reads, optionally after a restart that loses the first commands."""

    def __init__(self, wall: Wall) -> None:
        self.wall = wall
        self.incoming: asyncio.Queue[tuple[bytes, float | None]] = asyncio.Queue()
        self.answers: dict[bytes, tuple[bytes, ...]] = {}
        self.lost = self.truncated = 0
        self.writes: list[bytes] = []
        self.health = LinkHealth()
        self.opened = 0

    async def read(self) -> bytes:
        payload, at = await self.incoming.get()
        if at is not None:
            self.wall.now = BASE + timedelta(seconds=at)
        return payload

    async def write(self, payload: bytes) -> None:
        self.writes.append(payload)
        if len(self.writes) <= self.lost:
            return
        if len(self.writes) <= self.lost + self.truncated:
            self.receive(payload[1:].rstrip(b"\r"), b"  -> Unknown command")
            return
        self.receive(*self.answers.get(payload, ()))

    async def close(self) -> None:
        pass

    def receive(self, *payloads: bytes, at: float | None = None) -> None:
        for payload in payloads:
            self.incoming.put_nowait((payload, at))


@dataclass
class Harness:
    directory: Path
    clock: Clock = field(default_factory=Clock)
    wall: Wall = field(default_factory=Wall)
    link: ScriptedLink = field(init=False)

    def __post_init__(self) -> None:
        self.link = ScriptedLink(self.wall)

    def collector(self, source_type: str = "companion", **changes: Any) -> MeshCoreCollector:
        self.link.answers = dict(COMPANION if source_type == "companion" else CONSOLE)
        values: dict[str, Any] = {
            "name": "Fictional radio",
            "network_id": "fictional-network",
            "source_type": source_type,
            "transport": "tcp",
            "endpoint": "gateway.invalid",
            "expected_public_key": KEY,
            "enabled": True,
            "operation_timeout_seconds": 2,
            "handshake_timeout_seconds": 30,
            **changes,
        }
        if values["transport"] == "serial":
            values["endpoint"] = "/dev/fictional"
        settings = MeshCoreSettings(**values)
        return MeshCoreCollector(
            Database(URL.create("postgresql+psycopg", host="127.0.0.1")),
            RuntimeSource("synthetic", 1, 1, "bunny-ui-fixture", settings, None, (), EPOCH),
            ObservationSpool(self.directory / "spool", epoch=EPOCH),
            fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
        )


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    result = Harness(tmp_path)

    @asynccontextmanager
    async def open_link(
        _settings: MeshCoreSettings,
        *,
        ble_recovery_allowed: Callable[[], bool] | None = None,
        ble_open_failed: Callable[[LinkHealth], None] | None = None,
    ) -> AsyncGenerator[MeshCoreLink]:
        assert ble_recovery_allowed is None
        result.link.opened += 1
        yield result.link

    monkeypatch.setattr(meshcore_source, "open_link", open_link)
    monkeypatch.setattr(meshcore_source, "time", result.clock)
    monkeypatch.setattr(meshcore_source, "utc_now", result.wall)
    return result


async def eventually(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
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


async def losses(worker: MeshCoreCollector) -> list[tuple[str, int, float, float]]:
    """Return each durable gap as its reason, count, and seconds since the base time."""
    await worker.flush_losses()
    return [
        (
            gap["reason"],
            gap["count"],
            round((datetime.fromisoformat(gap["since"]) - BASE).total_seconds(), 3),
            round((datetime.fromisoformat(gap["until"]) - BASE).total_seconds(), 3),
        )
        for gap in worker.spool.gaps()
    ]


@pytest.mark.parametrize(("lost", "truncated"), [(0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1)])
def test_restarting_serial_repeater_recovers_on_the_same_connection(
    harness: Harness, lost: int, truncated: int
) -> None:
    async def scenario() -> None:
        worker = harness.collector("repeater_log", transport="serial")
        harness.link.lost, harness.link.truncated = lost, truncated
        harness.link.receive(b"boot: fictional radio init", b"\xff\xfe\x00", b"  -> ??: boot")
        started = harness.clock.monotonic()
        async with receiving(worker) as task:
            for attempt in range(1, lost + truncated + 1):
                await eventually(lambda attempt=attempt: len(harness.link.writes) == attempt)
                assert harness.link.writes == [VERSION] * attempt
                harness.clock.offset += 2
            await eventually(lambda: worker.transport_state == "connected")
            assert harness.clock.monotonic() - started < 30
            await eventually(lambda: worker.health.received == 4)
            expected = [VERSION] * (lost + truncated) + list(CONSOLE)
            await eventually(lambda: harness.link.writes == expected)
            assert harness.link.opened == 1 and not task.done()
            assert worker.health.radio_node_id == "meshcore:" + KEY
            assert worker.health.invalid == 0 and worker.health.traffic_received == 0

    asyncio.run(scenario())


def test_serial_greetings_are_bounded_by_the_original_deadline(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector("repeater_status", transport="serial")
        harness.link.lost = 1000
        limit = meshcore_source.SERIAL_GREETING_RETRIES + 1
        async with receiving(worker) as task:
            for attempt in range(1, limit + 1):
                await eventually(lambda attempt=attempt: len(harness.link.writes) == attempt)
                harness.clock.offset += 2
            await asyncio.sleep(0.7)
            assert harness.link.writes == [VERSION] * limit and not task.done()
            harness.clock.offset += 30
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == "radio_probe_timeout" and harness.link.opened == 1

    asyncio.run(scenario())


def test_tcp_repeater_still_fails_when_its_identity_reads_are_skipped(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector("repeater_log")
        harness.link.lost = 1
        async with receiving(worker) as task:
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == "repeater_identity_unavailable"
        assert harness.link.writes.count(VERSION) == 1 and worker.queue.empty()

    asyncio.run(scenario())


def test_partial_companion_metadata_does_not_end_the_serial_retry(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector(transport="serial")
        del harness.link.answers[APP_START]
        async with receiving(worker):
            await eventually(lambda: worker.health.radio_firmware == "v1.19.0")
            assert worker.transport_state == "handshake"
            harness.link.answers.update(COMPANION)
            harness.clock.offset += 2
            await eventually(lambda: worker.transport_state == "connected")
            await eventually(lambda: harness.link.writes == [*STARTUP, *STARTUP, CONTACTS])

    asyncio.run(scenario())


def test_startup_overflow_is_one_loss_dated_by_the_dropped_packets(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector(ingress_per_second=1)
        # The packets are already waiting when the startup requests are answered.
        for number in range(MAX_BUFFERED_OBSERVATIONS + 5):
            harness.link.receive(packet_log(number), at=number)
        async with receiving(worker):
            await eventually(lambda: worker.transport_state == "connected")
            await eventually(lambda: worker.health.code == "observation_buffer_limited")
            assert worker.queue.qsize() == MAX_BUFFERED_OBSERVATIONS + 1
            assert worker.health.traffic_received == MAX_BUFFERED_OBSERVATIONS
            assert worker.health.received == MAX_BUFFERED_OBSERVATIONS + 1
            assert int(worker.transport_dropped) == 5 and worker.health.invalid == 0
            assert await losses(worker) == [("initial_catalog_limited", 5, 128.0, 132.0)]
            # Later frames do not count the same loss again.
            harness.link.receive(packet_log(), at=200)
            await eventually(lambda: worker.health.traffic_received == 129)
            assert int(worker.transport_dropped) == 5 and len(await losses(worker)) == 1

    asyncio.run(scenario())


def test_failed_startup_still_records_its_overflow_and_damage_once(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        harness.link.answers = {DEVICE_QUERY: (b"\xfe\x01", DEVICE_INFO), APP_START: ()}
        for number in range(MAX_BUFFERED_OBSERVATIONS + 5):
            harness.link.receive(packet_log(number), at=number)
        async with receiving(worker) as task:
            await eventually(lambda: worker.health.radio_firmware is not None)
            harness.link.receive(SELF_INFO[:40], at=140)
            await asyncio.wait_for(asyncio.shield(task), 5)
        # One unknown frame, and one malformed frame that ended the session.
        assert worker.health.code == "malformed_self_info" and worker.health.invalid == 2
        # The held packets are lost with the overflow, and dated by their own arrival.
        count = MAX_BUFFERED_OBSERVATIONS + 5
        assert worker.queue.empty() and int(worker.transport_dropped) == count
        assert await losses(worker) == [("initial_catalog_limited", count, 0.0, 132.0)]
        assert worker.health.received == 0 and worker.health.radio_verified_at is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("source_type", "packet", "ending", "budget", "code"),
    [
        ("companion", packet_log(), OTHER_SELF_INFO, 4096, "radio_identity_mismatch"),
        ("companion", packet_log(), OLD_DEVICE_INFO, 4096, "unsupported_firmware"),
        ("companion", packet_log(), DEVICE_INFO, 3, "handshake_budget_exceeded"),
        ("repeater_log", log_line(), OLD_VERSION, 4096, "unsupported_firmware"),
        ("repeater_log", log_line(), b"ver", 3, "handshake_budget_exceeded"),
    ],
)
def test_rejected_startup_counts_the_packets_it_held(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    source_type: str,
    packet: bytes,
    ending: bytes,
    budget: int,
    code: str,
) -> None:
    monkeypatch.setattr(session, "MAX_STARTUP_RECORDS", budget)

    async def scenario() -> None:
        worker = harness.collector(source_type)
        harness.link.answers.clear()
        # The host clock steps backward once, so the last arrival is not the latest.
        for seconds in (3, 9, 5):
            harness.link.receive(packet, at=seconds)
        harness.link.receive(ending, at=50)
        async with receiving(worker) as task:
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == code and worker.health.invalid == 0
        assert worker.queue.empty() and int(worker.transport_dropped) == 3
        assert worker.health.received == worker.health.traffic_received == 0
        assert worker.health.radio_verified_at is None
        for _ in range(2):
            assert await losses(worker) == [("initial_catalog_limited", 3, 3.0, 9.0)]
        # Only the count and its interval are durable. No packet is.
        assert worker.spool.stats("synthetic").records == 0
        requests = STARTUP if source_type == "companion" else list(CONSOLE)
        assert harness.link.writes == requests[: len(harness.link.writes)]

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", ["MAX_STARTUP_RECORDS", "MAX_STARTUP_BYTES"])
@pytest.mark.parametrize(
    ("source_type", "packet", "damaged"),
    [
        ("companion", packet_log(), b"\x88\x00\xa5"),
        ("repeater_log", log_line(), log_line(b"zz")),
    ],
    ids=["companion", "repeater"],
)
@pytest.mark.parametrize(
    ("valid", "ending_at", "loss"),
    [(True, 12, (4, 3.0, 12.0)), (True, 1, (4, 1.0, 9.0)), (False, 12, (3, 3.0, 9.0))],
    ids=["latest-packet", "earliest-packet", "damaged"],
)
def test_the_packet_that_crosses_the_startup_budget_is_accounted(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    source_type: str,
    packet: bytes,
    damaged: bytes,
    valid: bool,
    ending_at: int,
    loss: tuple[int, float, float],
) -> None:
    # Three packets fill either budget exactly, so any fourth record crosses it.
    monkeypatch.setattr(session, limit, 3 if limit == "MAX_STARTUP_RECORDS" else 3 * len(packet))

    async def scenario() -> None:
        worker = harness.collector(source_type)
        harness.link.answers.clear()
        for seconds in (3, 9, 5):
            harness.link.receive(packet, at=seconds)
        harness.link.receive(packet if valid else damaged, at=ending_at)
        harness.link.receive(packet, at=50)
        async with receiving(worker) as task:
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == "handshake_budget_exceeded"
        assert worker.health.invalid == int(not valid)
        assert int(worker.transport_dropped) == loss[0]
        for _ in range(2):
            assert await losses(worker) == [("initial_catalog_limited", *loss)]
        # The session ended at the crossing record, and nothing unverified was published.
        assert harness.link.incoming.qsize() == 1
        assert worker.queue.empty() and worker.spool.stats("synthetic").records == 0
        assert worker.health.received == worker.health.traffic_received == 0
        assert worker.health.radio_verified_at is None
        requests = STARTUP if source_type == "companion" else list(CONSOLE)
        assert harness.link.writes == requests[: len(harness.link.writes)]

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["timeout", "stop", "cancellation"])
def test_unfinished_startup_counts_the_packets_it_held(harness: Harness, ending: str) -> None:
    async def scenario() -> None:
        worker, stop = harness.collector(), asyncio.Event()
        harness.link.answers.clear()
        for seconds in (3, 9, 5):
            harness.link.receive(packet_log(), at=seconds)
        # The unknown frame shows that every packet before it was consumed.
        harness.link.receive(b"\xfe\x01", at=50)
        task = asyncio.create_task(worker.receive(stop))
        await eventually(lambda: worker.health.invalid == 1)
        assert int(worker.transport_dropped) == 0 and worker.losses == {}
        if ending == "timeout":
            harness.clock.offset += 31
        elif ending == "stop":
            stop.set()
        else:
            task.cancel()
        done, _ = await asyncio.wait((task,), timeout=5)
        assert done == {task} and task.cancelled() is (ending == "cancellation")
        assert worker.health.code == ("radio_probe_timeout" if ending == "timeout" else None)
        assert worker.queue.empty() and int(worker.transport_dropped) == 3
        assert worker.health.received == 0 and worker.health.invalid == 1
        for _ in range(2):
            assert await losses(worker) == [("initial_catalog_limited", 3, 3.0, 9.0)]
        assert harness.link.writes == STARTUP

    asyncio.run(scenario())


def test_silent_startup_records_no_loss(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        harness.link.answers.clear()
        async with receiving(worker) as task:
            await eventually(lambda: harness.link.writes == STARTUP)
            harness.clock.offset += 31
            await asyncio.wait_for(asyncio.shield(task), 5)
        assert worker.health.code == "radio_probe_timeout"
        assert int(worker.transport_dropped) == 0 and await losses(worker) == []

    asyncio.run(scenario())


def test_closing_a_session_counts_each_unreleased_observation_once() -> None:
    def at(seconds: int) -> datetime:
        return BASE + timedelta(seconds=seconds)

    async def scenario() -> None:
        for unverified, packet in (
            (CompanionSession(KEY, "tcp"), packet_log()),
            (RepeaterSession(KEY, "repeater_log", "tcp"), log_line()),
        ):
            unverified.start()
            for seconds in (3, 9, 5):
                assert await unverified.consume(packet, at(seconds)) == ()
            assert unverified.startup_dropped == 0 and unverified.startup_loss is None
            for _ in range(2):
                unverified.close()
                assert unverified.startup_dropped == 3
                assert unverified.startup_loss == (at(3), at(9))
            with pytest.raises(SessionError, match="session_closed"):
                await unverified.consume(packet, at(10))
            assert unverified.startup_dropped == 3 and not unverified.ready

        # Closing loses nothing that was already released, and an empty buffer has no loss.
        unused = RepeaterSession(KEY, "repeater_log", "tcp")
        verified = CompanionSession(KEY, "tcp")
        verified.start()
        for payload in (packet_log(), DEVICE_INFO):
            assert await verified.consume(payload, at(1)) == ()
        assert len(await verified.consume(SELF_INFO, at(2))) == 2
        for empty in (verified, unused):
            empty.close()
            assert empty.startup_dropped == 0 and empty.startup_loss is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("source_type", "damaged", "invalid", "valid"),
    [
        ("companion", (b"\x88\x00\xa5", b"\x88\x00\xa5\x49\x00x", b"\xfe\x01"), 3, packet_log()),
        ("repeater_log", (log_line(b"0900zz"), log_line(b"09")), 2, log_line()),
    ],
)
def test_damaged_packet_logs_are_not_reported_as_missing_logs(
    harness: Harness, source_type: str, damaged: tuple[bytes, ...], invalid: int, valid: bytes
) -> None:
    async def scenario() -> None:
        worker = harness.collector(source_type)
        if source_type == "companion":
            harness.link.answers[CONTACTS] = (contact_start(1), contact(0), CONTACTS_END)
        stored = 2 if source_type == "companion" else 4
        async with receiving(worker):
            await eventually(lambda: worker.health.received == stored)
            expected = None if source_type == "companion" else "packet_log_unobserved"
            await eventually(lambda: worker.health.code == expected)
            harness.link.receive(*damaged)
            await eventually(lambda: worker.health.code == "packet_log_invalid")
            await eventually(lambda: worker.health.invalid == invalid)
            assert "build" not in worker.health.note and "0900" not in worker.health.note
            # Contacts, identity, and status are received records, but never packets.
            assert (worker.health.received, worker.health.traffic_received) == (stored, 0)
            harness.link.receive(valid)
            await eventually(lambda: worker.health.code is None)
            assert (worker.health.received, worker.health.traffic_received) == (stored + 1, 1)
            assert worker.health.invalid == invalid

    asyncio.run(scenario())


def test_ingress_limit_uses_arrival_times_for_a_released_startup_batch(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector(ingress_per_second=1)
        harness.link.answers.clear()
        for number in range(3):
            harness.link.receive(packet_log(number), at=2 * number)
        harness.link.receive(DEVICE_INFO, SELF_INFO, at=10)
        async with receiving(worker):
            await eventually(lambda: worker.health.received == 4)
            assert int(worker.transport_dropped) == 0 and worker.losses == {}
            queued = [worker.queue.get_nowait().observation for _ in range(3)]
            arrivals = [(item.received_at - BASE).total_seconds() for item in queued]
            assert arrivals == [0, 2, 4]

    asyncio.run(scenario())


def test_ingress_limit_still_applies_to_startup_and_live_bursts(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector(ingress_per_second=1)
        harness.link.answers.clear()
        harness.link.receive(*(packet_log(number) for number in range(3)), at=1)
        harness.link.receive(DEVICE_INFO, SELF_INFO, at=10)
        async with receiving(worker):
            await eventually(lambda: worker.health.received == 2)
            assert worker.health.traffic_received == 1
            # The loss is dated when the packets arrived, not at verification.
            assert await losses(worker) == [("transport_limited", 2, 1.0, 1.0)]
            harness.link.receive(packet_log(3), packet_log(4), at=20)
            await eventually(lambda: int(worker.transport_dropped) == 3)
            assert worker.health.traffic_received == 2
            # A host clock that steps backward must not block later packets.
            harness.link.receive(packet_log(5), at=5)
            await eventually(lambda: worker.health.traffic_received == 3)

    asyncio.run(scenario())


def test_full_contact_list_at_9600_baud_finishes_before_the_next_probe(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        contacts, step = 510, 51
        async with receiving(worker):
            await eventually(lambda: CONTACTS in harness.link.writes)
            harness.link.receive(contact_start(contacts))
            for first in range(0, contacts, step):
                last = first + step
                harness.link.receive(*(contact(number) for number in range(first, last)))
                # The local identity is one more received record.
                await eventually(lambda last=last: worker.health.received == last + 1)
                while not worker.queue.empty():
                    worker.queue.get_nowait()
                # Each framed contact takes 151 bytes of ten bits.
                harness.clock.offset += step * 151 * 10 / 9600
            assert harness.clock.offset > 80
            harness.link.receive(packet_log())
            await eventually(lambda: worker.health.traffic_received == 1)
            assert harness.link.writes == [*STARTUP, CONTACTS]
            harness.link.receive(CONTACTS_END)
            await eventually(lambda: harness.link.writes == [*STARTUP, CONTACTS, *STARTUP])
            await eventually(lambda: worker.health.probe_duration_seconds is not None)
            await eventually(lambda: worker.health.code is None)
            assert int(worker.transport_dropped) == 0 and worker.health.invalid == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((contact_start(2), contact(0), contact(1, kind=0), CONTACTS_END), None),
        ((contact_start(2), contact(0), CONTACTS_END), "contact_catalog_partial"),
        ((contact_start(2), contact(0), contact(1)[:-1], CONTACTS_END), "contact_catalog_partial"),
        ((b"\x01\x04",), "contact_catalog_unavailable"),
    ],
    ids=["transient", "missing", "malformed", "rejected"],
)
def test_contact_completeness_reaches_health_and_coverage(
    harness: Harness, answer: tuple[bytes, ...], code: str | None
) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        # The packet follows the listing, so its arrival shows the listing was consumed.
        harness.link.answers[CONTACTS] = (*answer, packet_log())
        async with receiving(worker):
            await eventually(lambda: worker.health.traffic_received == 1)
            await eventually(lambda: worker.health.code == code)
            assert worker.transport_state == "connected"
            coverage, note = meshcore_coverage(worker.settings, asdict(worker.health), "connected")
            assert coverage == ("connected" if code is None else "limited")
            assert ("contact list" in note) is (code is not None)
            assert "unavailable" not in note

    asyncio.run(scenario())


def test_silent_contact_list_does_not_defer_the_probe(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        async with receiving(worker):
            await eventually(lambda: CONTACTS in harness.link.writes)
            harness.clock.offset += 61
            await eventually(lambda: harness.link.writes == [*STARTUP, CONTACTS, *STARTUP])
            await eventually(lambda: worker.health.code == "contact_catalog_interrupted")
            assert worker.transport_state == "connected"

    asyncio.run(scenario())


def test_endless_contact_list_is_probed_at_its_fixed_deadline(harness: Harness) -> None:
    async def scenario() -> None:
        worker = harness.collector()
        async with receiving(worker):
            await eventually(lambda: CONTACTS in harness.link.writes)
            harness.link.receive(contact_start(510))
            for number in range(9):
                harness.link.receive(contact(number))
                await eventually(lambda number=number: worker.health.received == number + 2)
                assert harness.link.writes == [*STARTUP, CONTACTS]
                harness.clock.offset += 21
            assert harness.clock.offset > meshcore_source.CONTACT_CATALOG_SECONDS
            await eventually(lambda: harness.link.writes == [*STARTUP, CONTACTS, *STARTUP])
            await eventually(lambda: worker.health.probe_duration_seconds is not None)
            await eventually(lambda: worker.health.code == "contact_catalog_interrupted")
            assert "time limit" in worker.health.note
            assert worker.transport_state == "connected"
            # Contacts are never requested again on this connection.
            harness.clock.offset += 61
            await eventually(lambda: harness.link.writes.count(APP_START) == 3)
            assert harness.link.writes.count(CONTACTS) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("code", "reported", "coverage", "wording"),
    [
        ("packet_log_invalid", "connected", "limited", "none could be decoded"),
        ("packet_log_unobserved", "connected", "limited", "no packet log line"),
        ("contact_catalog_interrupted", "connected", "limited", "ended before it was complete"),
        ("contact_catalog_partial", "limited", "limited", "transport is limited"),
        ("contact_catalog_partial", "gap", "gap", "coverage has a gap"),
        (None, "connected", "connected", "RF coverage is unknown"),
    ],
)
def test_coverage_keeps_metadata_limits_apart_from_an_outage(
    harness: Harness, code: str | None, reported: str, coverage: str, wording: str
) -> None:
    settings = harness.collector("repeater_log").settings
    state, note = meshcore_coverage(settings, {"code": code}, reported)
    assert state == coverage and wording in note


@pytest.mark.parametrize("has_traffic_count", [False, True])
def test_health_saved_before_management_still_loads(has_traffic_count: bool) -> None:
    saved = asdict(SourceHealth(state="connected", received=7))
    del saved["radio_board"], saved["radio_firmware_reported_at"]
    if has_traffic_count:
        saved["traffic_received"] = 5
    else:
        del saved["traffic_received"]
    assert SourceHealth(**saved) == SourceHealth(
        state="connected", received=7, traffic_received=5 if has_traffic_count else 0
    )
