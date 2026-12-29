"""Lost initial serial requests recover locally without flooding partial dumps."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.runtime import direct_source
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame
from bunnyui_meshtastic_direct.transport import LinkHealth, RadioTransportError
from google.protobuf.message import DecodeError

from .fake_gateway import LOCAL, Outbound
from .test_runtime import SOURCE, collector, eventually, live_count, running, seed

pytestmark = pytest.mark.integration

RESERVED_NONCES = {0, 1, 69420, 69421}
CONSOLE = b"Fictional startup console\n" * 500


def outbound(connection: int, raw: bytes) -> Outbound:
    try:
        message = mesh_pb2.ToRadio.FromString(raw)
    except DecodeError:
        return Outbound(connection, "undecodable", None)
    variant = message.WhichOneof("payload_variant")
    nonce = (
        message.want_config_id
        if variant == "want_config_id"
        else message.heartbeat.nonce
        if variant == "heartbeat"
        else None
    )
    return Outbound(connection, variant, nonce)


def assert_only_requests(record: list[Outbound], count: int) -> None:
    """Judge the complete record from the test body.

    The transport turns any exception raised inside a fake stream, including an
    AssertionError, into write_failed. An assertion there cannot fail a test.
    """
    assert record
    nonce = record[0].nonce
    assert nonce is not None and nonce not in RESERVED_NONCES
    assert record == [Outbound(1, "want_config_id", nonce)] * count


class StartingRadio:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.incoming: asyncio.Queue[bytes] = asyncio.Queue()
        self.outbound: list[Outbound] = []
        self.connections = 0
        self.closed = False
        self.decoder = FrameDecoder()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def serial(_settings: DirectSettings) -> StartingRadio:
            self.connections += 1
            return self

        monkeypatch.setattr("bunnyui_meshtastic_direct.transport._serial_stream", serial)

    async def receive(self) -> bytes:
        return await self.incoming.get()

    def reply(self, message: mesh_pb2.FromRadio) -> None:
        self.incoming.put_nowait(frame(message.SerializeToString()))

    async def send(self, wire: bytes) -> None:
        # Record everything first. A rejection below never reaches the test body.
        requests = [outbound(self.connections, raw) for raw in self.decoder.feed(wire)]
        self.outbound.extend(requests)
        for request in requests:
            assert request.variant == "want_config_id"
            assert request.nonce is not None and request.nonce not in RESERVED_NONCES
            self.answer(request.nonce)

    def answer(self, nonce: int) -> None:
        if self.mode in {"boot", "announced"} and len(self.outbound) == 1:
            first = (
                b"\xff\xff\xff\xff"
                if self.mode == "boot"
                else mesh_pb2.FromRadio(rebooted=True).SerializeToString()
            )
            self.incoming.put_nowait(frame(first) + CONSOLE)
        elif self.mode in {"boot", "announced", "verified"}:
            self.reply(mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
            self.reply(
                mesh_pb2.FromRadio(
                    metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.4.synthetic")
                )
            )
            self.reply(mesh_pb2.FromRadio(config_complete_id=nonce))
        elif self.mode == "partial":
            self.reply(mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))

    async def close(self) -> None:
        self.closed = True


class PolicyClock:
    """Scripted time for direct_source only. The event loop keeps its real clock."""

    def __init__(self) -> None:
        self.elapsed = 0.0

    def monotonic(self) -> float:
        return 1000.0 + self.elapsed


class LateRetryRadio(StartingRadio):
    """The first idle read ends 0.25 s before the deadline, then the retry fails."""

    def __init__(self, clock: PolicyClock, failure: str) -> None:
        super().__init__("silent")
        self.clock = clock
        self.failure = failure

    async def receive(self) -> bytes:
        try:
            return await super().receive()
        finally:
            self.clock.elapsed = 14.75

    async def send(self, wire: bytes) -> None:
        await super().send(wire)
        if len(self.outbound) == 2:
            if self.failure == "backend":
                raise OSError("fictional private backend detail")
            await asyncio.Event().wait()


class QuietLink:
    """A usable link to a radio that never answers. Each read costs one idle timeout."""

    def __init__(self, clock: PolicyClock, idle_seconds: float) -> None:
        self.clock = clock
        self.idle_seconds = idle_seconds
        self.health = LinkHealth()
        self.outbound: list[Outbound] = []
        self.written_at: list[float] = []
        self.closed = False

    async def read(self) -> bytes:
        await asyncio.sleep(0)
        self.clock.elapsed += self.idle_seconds
        raise RadioTransportError("read_timeout")

    async def write(self, payload: bytes) -> None:
        self.outbound.append(outbound(1, payload))
        self.written_at.append(self.clock.elapsed)

    async def close(self) -> None:
        self.closed = True


def serial_collector(database: Database, tmp_path: Path) -> DirectCollector:
    repository = seed(database, 4403)
    source = repository.load(SOURCE, 2)
    assert isinstance(source.settings, DirectSettings)
    settings = replace(source.settings, transport="serial", endpoint="/dev/fictional-boot")
    service = SourceService(PostgresSourceRepository(database), None)
    saved = service.save_direct_source(settings, "fixture", "serial", source_id=SOURCE, revision=2)
    return collector(
        database, repository.start_generation(SOURCE, saved.revision), tmp_path / "spool"
    )


@pytest.mark.parametrize(
    ("mode", "requests"), [("boot", 2), ("announced", 2), ("partial", 1), ("silent", 3)]
)
def test_serial_initial_request_retries_are_bounded_and_stop_after_identity(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, requests: int
) -> None:
    async def scenario() -> None:
        radio = StartingRadio(mode)
        radio.install(monkeypatch)
        worker = serial_collector(database, tmp_path)
        async with running(worker):
            await eventually(lambda: bool(radio.outbound))
            if mode in {"boot", "announced"}:
                await eventually(lambda: worker.health.radio_verified_at is not None)
                assert worker.health.radio_node_id == f"!{LOCAL:08x}"
                assert worker.health.radio_firmware == "2.8.4.synthetic"
            else:
                await eventually(lambda: len(radio.outbound) == requests)
                await asyncio.sleep(2.2)
                assert worker.health.radio_verified_at is None
            assert live_count(database) == 0
        assert_only_requests(radio.outbound, requests)
        assert radio.connections == 1 and radio.closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("forbidden", "recorded"),
    [
        (
            mesh_pb2.ToRadio(packet=mesh_pb2.MeshPacket(id=7, to=0xFFFFFFFF)),
            Outbound(1, "packet", None),
        ),
        (mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat(nonce=1)), Outbound(1, "heartbeat", 1)),
        (mesh_pb2.ToRadio(want_config_id=1), Outbound(1, "want_config_id", 1)),
    ],
    ids=["packet", "nodeinfo-heartbeat", "reserved-request"],
)
def test_forbidden_write_after_identity_is_recorded_despite_transport_normalization(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    forbidden: mesh_pb2.ToRadio,
    recorded: Outbound,
) -> None:
    """Break the collector on purpose to prove that the shared guard would notice."""

    async def scenario() -> None:
        radio = StartingRadio("verified")
        radio.install(monkeypatch)
        monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 0.0)

        def forbidden_probe(_self: RadioSession) -> bytes:
            return forbidden.SerializeToString()

        monkeypatch.setattr(RadioSession, "probe", forbidden_probe)
        worker = serial_collector(database, tmp_path)
        async with running(worker) as task:
            await eventually(task.done)
        # The fake rejected the write, but the collector saw a routine failure.
        assert worker.health.radio_verified_at is not None
        assert worker.health.code == "write_failed"
        assert radio.outbound[1:] == [recorded]
        for count in (1, 2):
            with pytest.raises(AssertionError):
                assert_only_requests(radio.outbound, count)
        assert_only_requests(radio.outbound[:1], 1)
        assert radio.closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("transport", "endpoint", "written_at"),
    [
        ("serial", "/dev/fictional-boot", [0.0, 2.0, 4.0]),
        ("tcp", "127.0.0.1", [0.0]),
        ("ble", "02:00:00:00:00:01", [0.0]),
    ],
)
def test_silent_startup_ends_at_the_original_deadline_and_only_serial_retries(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: Literal["serial", "tcp", "ble"],
    endpoint: str,
    written_at: list[float],
) -> None:
    async def scenario() -> None:
        source = seed(database, 4403).start_generation(SOURCE, 2)
        assert isinstance(source.settings, DirectSettings)
        settings = replace(source.settings, transport=transport, endpoint=endpoint)
        assert settings.operation_timeout_seconds == 2
        assert settings.handshake_timeout_seconds == 15
        worker = collector(database, replace(source, settings=settings), tmp_path / "spool")
        clock = PolicyClock()
        link = QuietLink(clock, settings.operation_timeout_seconds)

        @asynccontextmanager
        async def opened(_: DirectSettings, **_options: object) -> AsyncGenerator[QuietLink]:
            try:
                yield link
            finally:
                await link.close()

        monkeypatch.setattr(direct_source, "open_link", opened)
        monkeypatch.setattr(direct_source, "time", clock)
        await asyncio.wait_for(worker.receive(asyncio.Event()), 8)
        assert worker.health.code == "radio_probe_timeout"
        assert worker.health.radio_verified_at is None
        # Two-second reads first cross the 15-second deadline at 16 seconds. A
        # deadline restarted by either retry would end later than that.
        assert clock.elapsed == 16
        assert link.written_at == written_at
        assert_only_requests(link.outbound, len(written_at))
        assert link.closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("failure", "code"), [("stalled", "radio_probe_timeout"), ("backend", "write_failed")]
)
def test_late_retry_write_obeys_the_original_deadline_and_keeps_backend_failures(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, code: str
) -> None:
    async def scenario() -> None:
        clock = PolicyClock()
        radio = LateRetryRadio(clock, failure)
        radio.install(monkeypatch)
        worker = serial_collector(database, tmp_path)
        monkeypatch.setattr(direct_source, "time", clock)
        # The retry has 0.25 s left, but its own operation timeout is 2 s. Without
        # the outer budget, a stalled write would report write_timeout instead.
        await asyncio.wait_for(worker.receive(asyncio.Event()), 8)
        assert worker.health.code == code
        assert_only_requests(radio.outbound, 2)
        assert radio.connections == 1 and radio.closed

    asyncio.run(scenario())
