"""Real source processes stop during stalled ownership and transport operations."""

import asyncio
import multiprocessing
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import utc_now
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_supervisor import AdmissionGate, SourceSupervisor
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.services.sources import SourceService
from bunnyui.storage.accounts import Account
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, RuntimeState
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic_direct.transport import BleClient
from process_accounts import Accounts
from sqlalchemy import select, text
from sqlalchemy.engine import URL

from .fake_gateway import LOCAL, FakeGateway
from .test_runtime import SOURCE, collector, eventually, observation_key_file, project, seed
from .test_transport import FakeBleClient

pytestmark = pytest.mark.integration


class PausableDatabase:
    """Stop forwarding application bytes while both TCP sockets remain open."""

    def __init__(self, port: int) -> None:
        self.upstream_port = port
        self.resume = asyncio.Event()
        self.resume.set()
        self.writers: set[asyncio.StreamWriter] = set()
        self.tasks: set[asyncio.Task[None]] = set()

    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        current = asyncio.current_task()
        assert current is not None
        self.tasks.add(current)
        upstream: asyncio.StreamWriter | None = None

        async def copy(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
            while chunk := await source.read(65536):
                await self.resume.wait()
                target.write(chunk)
                await target.drain()

        try:
            other, upstream = await asyncio.open_connection("127.0.0.1", self.upstream_port)
            self.writers.update((writer, upstream))
            async with asyncio.TaskGroup() as group:
                group.create_task(copy(reader, upstream))
                group.create_task(copy(other, writer))
        except Exception:
            pass
        finally:
            for stream in (writer, upstream):
                if stream is not None:
                    self.writers.discard(stream)
                    stream.close()
            self.tasks.discard(current)

    async def close(self) -> None:
        self.resume.set()
        for writer in tuple(self.writers):
            writer.close()
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def test_blackholed_database_expires_radio_admission_before_probe_deadline(
    database: Database, tmp_path: Path, process_accounts: Accounts
) -> None:
    async def check() -> None:
        assert database.engine.url.port is not None
        proxy = PausableDatabase(database.engine.url.port)
        server = await asyncio.start_server(proxy.connection, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        with database.session() as session:
            schema = session.scalar(text("SELECT current_schema()"))
        assert isinstance(schema, str)
        connectors = process_accounts.database(database.engine, Account.CONNECTORS)
        proxied = Database(connectors.engine.url.set(port=port), schema=schema)
        stop = Event()
        config = Config(
            proxied.engine.url,
            "fixture",
            fixture_mode=False,
            runtime_dir=tmp_path,
            observation_fingerprint_key_file=observation_key_file(tmp_path),
        )
        supervisor = SourceSupervisor(config, proxied)
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = None
            try:
                async with FakeGateway(live_once=False) as gateway:
                    seed(database, gateway.port)
                    running = pool.submit(supervisor.run, stop, poll_seconds=0.05)
                    await eventually(
                        lambda: (
                            SOURCE in supervisor.children
                            and supervisor.children[SOURCE].verified_once
                        )
                    )
                    proxy.resume.clear()
                    started = asyncio.get_running_loop().time()
                    await eventually(lambda: not gateway.writers, timeout=8)
                    assert asyncio.get_running_loop().time() - started < 8
                    assert not supervisor.admission.is_set()
                    gateway.assert_safe_outbound()
            finally:
                stop.set()
                proxy.resume.set()
                if running is not None:
                    await asyncio.wait_for(asyncio.wrap_future(running), 15)
                server.close()
                await proxy.close()
                await server.wait_closed()
                proxied.dispose()

    asyncio.run(check())


def stalled_bluetooth_child(
    config: Config,
    url: URL,
    schema: str,
    generation: int,
    pipe: Connection,
    gate: AdmissionGate,
    markers: Path,
) -> None:
    class StalledClient:
        is_connected = False

        async def connect(self) -> None:
            self.is_connected = True
            (markers / "connect").touch()
            await asyncio.Event().wait()

        async def disconnect(self) -> None:
            self.is_connected = False
            (markers / "disconnect").touch()

        async def start_notify(
            self, characteristic: str, callback: Callable[[object, bytearray], None]
        ) -> None:
            raise AssertionError("stalled connection cannot subscribe")

        async def read_gatt_char(self, characteristic: str) -> bytearray:
            raise AssertionError("stalled connection cannot read")

        async def write_gatt_char(
            self, characteristic: str, data: bytes, *, response: bool
        ) -> None:
            raise AssertionError("stalled connection cannot write")

    async def factory(_endpoint: str, _disconnected: Callable[[object], None]) -> BleClient:
        return StalledClient()

    with patch("bunnyui_meshtastic_direct.transport._ble_client", factory):
        source_supervisor._child(  # pyright: ignore[reportPrivateUsage]
            config, url, schema, SOURCE, 2, generation, pipe, gate
        )


def test_stopping_spawned_stalled_ble_connect_disconnects_without_force_kill(
    database: Database, tmp_path: Path
) -> None:
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = False
        schema = session.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str)
    service = SourceService(PostgresSourceRepository(database), None)
    network = service.create_network("Fictional stalled mesh", "fixture", "network")
    settings = DirectSettings(
        "Fictional stalled BLE",
        network.id,
        "ble",
        "AA:BB:CC:DD:EE:FF",
        f"!{LOCAL:08x}",
        operation_timeout_seconds=60,
    )
    saved = service.save_direct_source(settings, "fixture", "save", source_id=SOURCE)
    service.save_direct_source(
        replace(settings, enabled=True),
        "fixture",
        "enable",
        source_id=SOURCE,
        revision=saved.revision,
    )
    source = SourceRuntimeRepository(database).start_generation(SOURCE, 2)
    config = Config(
        database.engine.url,
        "fixture",
        fixture_mode=False,
        runtime_dir=tmp_path / "runtime",
        observation_fingerprint_key_file=observation_key_file(tmp_path),
        bluetooth_enabled=True,
    )
    context = multiprocessing.get_context("spawn")
    read, write = context.Pipe(duplex=False)
    gate = AdmissionGate()
    gate.set()
    child = context.Process(
        target=stalled_bluetooth_child,
        args=(config, database.engine.url, schema, source.generation, write, gate, tmp_path),
    )
    try:
        child.start()
        write.close()
        assert read.poll(8)
        assert read.recv()[0] == "heartbeat"
        # The marker establishes actual connection entry, not just child startup.
        deadline = time.monotonic() + 5
        while not (tmp_path / "connect").exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        child.terminate()
        child.join(8)
        assert not child.is_alive() and child.exitcode == 0
        assert (tmp_path / "disconnect").exists()
        with database.session() as session:
            reports = list(
                session.scalars(
                    select(CommittedWork).where(CommittedWork.kind == "mqtt.source.health")
                )
            )
            assert any(row.payload["health"]["state"] == "stopped" for row in reports)
    finally:
        if child.is_alive():
            child.kill()
            child.join(3)
        with suppress(ValueError):
            child.close()
        read.close()


def test_stop_during_existing_disconnect_waits_for_its_bounded_cleanup(
    database: Database, tmp_path: Path
) -> None:
    class SlowDisconnect(FakeBleClient):
        def __init__(self) -> None:
            super().__init__()
            self.disconnect_started = asyncio.Event()
            self.disconnect_completed = False

        async def read_gatt_char(self, characteristic: str) -> bytearray:
            raise OSError("fictional radio read failure")

        async def disconnect(self) -> None:
            self.disconnect_started.set()
            await asyncio.sleep(0.5)
            await super().disconnect()
            self.disconnect_completed = True

    async def check() -> None:
        repository = seed(database, 9)
        source = repository.start_generation(SOURCE, 2)
        assert isinstance(source.settings, DirectSettings)
        worker: DirectCollector = collector(
            database,
            replace(
                source,
                settings=replace(source.settings, transport="ble", endpoint="AA:BB:CC:DD:EE:FF"),
            ),
            tmp_path,
        )
        client = SlowDisconnect()

        async def factory(_endpoint: str, disconnected: Callable[[object], None]) -> BleClient:
            client.disconnected = disconnected
            return client

        stop = asyncio.Event()
        with patch("bunnyui_meshtastic_direct.transport._ble_client", factory):
            running = asyncio.create_task(worker.run(stop, lambda: None))
            await asyncio.wait_for(client.disconnect_started.wait(), 3)
            stop.set()
            await asyncio.wait_for(running, 4)
        assert client.disconnect_completed and not client.is_connected
        assert client.close_count == 1
        assert worker.health.state == "stopped"

    asyncio.run(check())


def test_slow_gap_backlog_does_not_expire_a_healthy_radio_lease(
    database: Database, tmp_path: Path
) -> None:
    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            repository = seed(database, gateway.port)
            spool = ObservationSpool(tmp_path / "spool", epoch=repository.epoch())
            now = utc_now()
            for index in range(128):
                since = now + timedelta(microseconds=index * 2)
                spool.record_gap(
                    SOURCE,
                    since,
                    since + timedelta(microseconds=1),
                    1,
                    "queue_full",
                    gap_id=f"slow-gap-{index}",
                )
            for gap in spool.gaps():
                repository.submit_gap(gap)
            project(database)
            acknowledged = 0
            original = ObservationSpool.acknowledge_gap

            def slow_ack(self: ObservationSpool, gap_id: str) -> None:
                nonlocal acknowledged
                time.sleep(0.05)
                original(self, gap_id)
                acknowledged += 1

            config = Config(
                database.engine.url,
                "fixture",
                fixture_mode=False,
                runtime_dir=tmp_path,
                observation_fingerprint_key_file=observation_key_file(tmp_path),
            )
            supervisor = SourceSupervisor(config, database)
            stop = Event()
            with (
                patch.object(ObservationSpool, "acknowledge_gap", slow_ack),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                running = pool.submit(supervisor.run, stop, poll_seconds=0.05)
                try:
                    await eventually(
                        lambda: (
                            SOURCE in supervisor.children
                            and supervisor.children[SOURCE].verified_once
                        ),
                        timeout=12,
                    )
                    child = supervisor.children[SOURCE]
                    await eventually(lambda: acknowledged == 128, timeout=12)
                    assert supervisor.children[SOURCE] is child and child.process.is_alive()
                    assert supervisor.admission.is_set() and gateway.connections == 1
                    assert repository.load(SOURCE, 2).generation == 1
                    assert not spool.gaps()
                    gateway.assert_safe_outbound()
                finally:
                    stop.set()
                    await asyncio.wait_for(asyncio.wrap_future(running), 15)

    asyncio.run(check())
