"""Loopback radio sessions through the real collector, spool, and PostgreSQL."""

import asyncio
import base64
import multiprocessing
import os
import signal
import time
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import timedelta
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event as ProcessEvent
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError, SourceHealth
from bunnyui.domain.workspace import TimeRange, Workspace, WorkspaceQuery
from bunnyui.ports.plugins import ConfiguredSourceCollector
from bunnyui.runtime import direct_source, observation_collector, source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProvider,
    SourceProviderRegistry,
)
from bunnyui.runtime.source_supervisor import (
    AdmissionGate,
    SourceSupervisor,
    source_process_lock,
)
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.models import CommittedWork, RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import (
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceHealthRow,
    SourceSettingsRow,
)
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic.generated.meshtastic import (
    config_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from bunnyui_meshtastic_direct import MANIFEST as DIRECT_MANIFEST
from bunnyui_meshtastic_direct.framing import frame
from sqlalchemy import func, select, text

from .fake_gateway import LOCAL, NEIGHBOR, PEER, FakeGateway
from .test_session import damaged_node

pytestmark = pytest.mark.integration
SOURCE = "synthetic-direct-source"
OBSERVATION_KEY = bytes(range(32))


def observation_key_file(directory: Path) -> Path:
    """Supply a fictional shared key to spawned collectors, which have no fallback."""
    path = directory / "observation-fingerprint-key"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(base64.b64encode(OBSERVATION_KEY))
    return path


class SupervisorClock:
    """Advance only supervisor policy time, leaving asyncio and children real."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += seconds


def hold_radio_lock(directory: Path, acquired: Connection, release: ProcessEvent) -> None:
    descriptor = source_process_lock(directory, f"!{LOCAL:08x}")
    try:
        acquired.send("locked")
        release.wait(20)
    finally:
        os.close(descriptor)
        acquired.close()


class _HoldingDirectCollector:
    def __init__(self) -> None:
        self.transport_state = "connected"
        self.serves_apps = False

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None:
        heartbeat()
        await stop.wait()


def _holding_direct_collector(_context: SourceCollectorContext) -> ConfiguredSourceCollector:
    return _HoldingDirectCollector()


def _holding_direct_providers() -> SourceProviderRegistry:
    return SourceProviderRegistry(
        (
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=_holding_direct_collector,
                validate_connection=None,
            ),
        )
    )


def manual_supervisor(database: Database, directory: Path) -> SourceSupervisor:
    supervisor = SourceSupervisor(
        Config(
            database.engine.url,
            "unused",
            fixture_mode=False,
            runtime_dir=directory,
            observation_fingerprint_key_file=observation_key_file(directory),
        ),
        database,
    )
    with database.session() as session:
        schema = session.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str)
    supervisor.schema = schema
    supervisor.admission.set()
    return supervisor


async def reconcile_until(
    supervisor: SourceSupervisor,
    predicate: Callable[[], bool],
    timeout: float = 12,
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        supervisor.admission.set()
        supervisor.reconcile()
        if predicate():
            return
        assert time.monotonic() < deadline, "bounded supervision did not complete"
        await asyncio.sleep(0.05)


async def stop_supervisor(supervisor: SourceSupervisor) -> None:
    stop = Event()
    stop.set()
    await asyncio.to_thread(supervisor.run, stop)


async def eventually(predicate: Callable[[], bool], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    pause = 0.05
    while not predicate():
        assert time.monotonic() < deadline, "bounded fixture condition did not complete"
        await asyncio.sleep(pause)
        # A predicate may ask the API, which accepts 240 requests in a minute.
        pause = min(pause * 1.1, 0.5)


def seed(database: Database, port: int) -> SourceRuntimeRepository:
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = False
    service = SourceService(PostgresSourceRepository(database), None)
    network = service.create_network("Fictional direct mesh", "fixture", "network")
    settings = DirectSettings(
        "Fictional TCP gateway",
        network.id,
        "tcp",
        "127.0.0.1",
        f"!{LOCAL:08x}",
        port=port,
        operation_timeout_seconds=2,
        handshake_timeout_seconds=15,
    )
    saved = service.save_direct_source(settings, "fixture", "save", source_id=SOURCE)
    service.save_direct_source(
        replace(settings, enabled=True),
        "fixture",
        "enable",
        source_id=SOURCE,
        revision=saved.revision,
    )
    return SourceRuntimeRepository(database)


def collector(
    database: Database,
    source: RuntimeSource,
    directory: Path,
    allowed: Callable[[], bool] = lambda: True,
) -> DirectCollector:
    return DirectCollector(
        database,
        source,
        ObservationSpool(directory, epoch=source.epoch),
        allowed,
        fingerprinter=HmacObservationFingerprinter(OBSERVATION_KEY, "fictional-v1"),
    )


@asynccontextmanager
async def running(worker: DirectCollector) -> AsyncGenerator[asyncio.Task[None]]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, lambda: None))
    try:
        yield task
    finally:
        stop.set()
        await asyncio.wait_for(task, 8)


def receipt_count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(IngestionReceiptRow)) or 0


def live_count(database: Database) -> int:
    with database.session() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(IngestionReceiptRow)
                .where(IngestionReceiptRow.ingest_class == "live")
            )
            or 0
        )


def project(database: Database) -> Workspace:
    with Projector(database) as projector:
        while projector.run_once():
            pass
    return PostgresObservationRepository(database).read_workspace(
        WorkspaceQuery(use_default_range=True)
    )


CROWD = {0x20000000 + number for number in range(300)}


class CrowdedGateway(FakeGateway):
    crowd = CROWD

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        messages = super()._handshake(nonce)
        catalog: list[mesh_pb2.FromRadio] = []
        for number in sorted(self.crowd):
            node = mesh_pb2.NodeInfo(num=number)
            node.user.id = f"!{node.num:08x}"
            node.user.long_name = f"Fictional cached node {number:x}"
            catalog.append(mesh_pb2.FromRadio(node_info=node))
        return [*messages[:4], *catalog, *messages[4:]]


def named_radios(database: Database) -> set[int]:
    with database.session() as session:
        return {
            row.admitted_payload["node_claim"]["native_id"]
            for row in session.scalars(select(IngestionReceiptRow))
            if row.admitted_payload.get("node_claim")
        }


def test_a_long_radio_list_arrives_whole_with_the_first_session(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        # No later probe can fill a hole.
        monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
        async with CrowdedGateway(live_once=False) as gateway:
            repository = seed(database, gateway.port)
            source = repository.start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path)
            async with running(worker) as task:
                await eventually(lambda: named_radios(database) >= CROWD, 30)
                assert not task.done()
            assert not worker.spool.gaps()
            assert worker.transport_dropped == worker.local_dropped == 0
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_a_live_packet_stays_live_while_a_long_radio_list_waits_for_the_database(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
        for module in (direct_source, observation_collector):
            monkeypatch.setattr(module, "QUEUE_CAPACITY", 64)
        async with CrowdedGateway(live_once=False) as gateway:
            repository = seed(database, gateway.port)
            source = repository.start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path)
            storage_ready = Event()
            append = worker.ingestion.append

            def wait_and_append(item: IngestionDelivery) -> object:
                storage_ready.wait(20)
                return append(item)

            monkeypatch.setattr(worker.ingestion, "append", wait_and_append)
            async with running(worker) as task:
                try:
                    await eventually(lambda: len(worker.fresh) >= 40)
                    user = mesh_pb2.User(id=f"!{PEER:08x}", long_name="During the list")
                    await gateway.send(
                        gateway.live_packet(
                            portnums_pb2.NODEINFO_APP, user.SerializeToString(), 1000
                        )
                    )
                    # Long enough for the rest of the list, if nothing held it back.
                    await asyncio.sleep(3)
                finally:
                    storage_ready.set()
                await eventually(lambda: named_radios(database) >= CROWD, 30)
                await eventually(lambda: live_count(database) == 1)
                assert not task.done()

    asyncio.run(check())


def test_catalog_and_ingress_loss_survive_without_stopping_collection(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1.1)
        monkeypatch.setattr(direct_source, "CACHE_BACKLOG_LIMIT", 40)
        # Each short interval repeats what the database does not have yet, so a slow
        # computer needs a list that it can store between two of them.
        crowd = set(sorted(CROWD)[:60])
        async with CrowdedGateway(live_once=False) as gateway:
            gateway.crowd = crowd
            repository = seed(database, gateway.port)
            source = repository.start_generation(SOURCE, 2)
            assert isinstance(source.settings, DirectSettings)
            worker = collector(
                database,
                replace(source, settings=replace(source.settings, ingress_per_second=1)),
                tmp_path,
            )
            async with running(worker) as task:
                await eventually(lambda: worker.health.radio_verified_at is not None)
                await eventually(lambda: len(worker.spool.gaps()) >= 1)
                gaps = worker.spool.gaps()
                assert "initial_catalog_limited" in {gap["reason"] for gap in gaps}
                assert "transport_limited" not in {gap["reason"] for gap in gaps}
                assert all(gap["count"] > 0 and gap["until"] > gap["since"] for gap in gaps)
                assert not task.done()

                # Records dropped before durable acknowledgement are retried
                # on a later probe rather than hidden by the session digest.
                await eventually(lambda: named_radios(database) >= crowd, 30)
                # One more probe is already scheduled at the short interval. Only
                # its completion schedules the next one at the long interval.
                verified = worker.health.radio_verified_at
                monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
                await eventually(
                    lambda: (
                        worker.health.radio_verified_at != verified
                        and not worker.health.probe_active
                    )
                )
                for packet_id in (1000, 1001):
                    await gateway.send(
                        gateway.live_packet(
                            portnums_pb2.NODEINFO_APP,
                            mesh_pb2.User(
                                id=f"!{PEER:08x}", long_name="After flood"
                            ).SerializeToString(),
                            packet_id,
                        )
                    )
                await eventually(lambda: live_count(database) == 1)
                await eventually(
                    lambda: any(gap["reason"] == "transport_limited" for gap in worker.spool.gaps())
                )
                assert not task.done()
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_the_settings_of_a_radio_are_recorded_with_their_local_key(
    database: Database, tmp_path: Path
) -> None:
    class ConfiguredGateway(FakeGateway):
        slot = 20

        def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
            lora = config_pb2.Config.LoRaConfig(
                use_preset=True, region=config_pb2.Config.LoRaConfig.US, channel_num=self.slot
            )
            settings = mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora))
            messages = super()._handshake(nonce)
            return [*messages[:4], settings, *messages[4:]]

    async def check() -> None:
        async with ConfiguredGateway(live_once=False) as gateway:
            repository = seed(database, gateway.port)
            for slot in (20, 20, 21):
                gateway.slot = slot
                worker = collector(
                    database, repository.start_generation(SOURCE, 2), tmp_path / "spool"
                )
                async with running(worker):
                    await eventually(lambda now=worker: now.health.radio_verified_at is not None)
                project(database)
            with database.session() as session:
                rows = session.execute(
                    select(SourceSettingsRow.settings, SourceSettingsRow.settings_key).order_by(
                        SourceSettingsRow.since
                    )
                ).all()
            assert [name for name, _ in rows] == ["LongFast", "LongFast"]
            assert None not in {key for _, key in rows} and len({key for _, key in rows}) == 2

    asyncio.run(check())


def test_verified_live_neighbor_and_node_then_cached_reconnect_do_not_inflate_traffic(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            first = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            async with running(first):
                await eventually(lambda: live_count(database) == 2)
                assert first.health.radio_node_id == f"!{LOCAL:08x}"
                assert first.health.radio_firmware == "2.8.3.65961e2"
                assert first.health.radio_verified_at is not None
            before = project(database)
            assert before.statistics.logical_packets == before.statistics.receptions == 2
            assert any(link.evidence == "reported_neighbor" for link in before.links)
            count = receipt_count(database)
            second = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            async with running(second):
                await eventually(lambda: receipt_count(database) >= count + 4)
                assert second.health.radio_verified_at is not None
            after = project(database)
            assert after.statistics.logical_packets == after.statistics.receptions == 2
            assert after.statistics.link_samples == before.statistics.link_samples
            assert after.statistics.excluded_observations > before.statistics.excluded_observations
            with database.session() as session:
                receipts = list(session.scalars(select(IngestionReceiptRow)))
                assert {row.admitted_payload["connection"] for row in receipts} == {"tcp"}
                neighbor = next(row for row in receipts if row.admitted_payload["packet_id"] == 100)
                assert neighbor.admitted_payload["snr_db"] == 9
                assert {row.admitted_payload["fingerprint_kind"] for row in receipts} == {
                    "decoded_payload.hmac-sha256.v1:fictional-v1"
                }
                assert neighbor.admitted_payload["neighbors"] == {
                    "reporter": PEER,
                    "neighbors": [{"native_id": NEIGHBOR, "snr_db": -5.0}],
                    "interval_seconds": 21600,
                }
                live_rows = list(
                    session.scalars(
                        select(ObservationHistoryRow).where(ObservationHistoryRow.counts_as_traffic)
                    )
                )
                assert len(live_rows) == 2
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_unreadable_catalog_frames_are_reported_without_reconnecting(
    database: Database,
    tmp_path: Path,
) -> None:
    class DamagedCatalogGateway(FakeGateway):
        async def reply(
            self, writer: asyncio.StreamWriter, messages: list[mesh_pb2.FromRadio]
        ) -> None:
            await super().reply(writer, messages[:4])
            # One undecodable stored node and one variant from later firmware.
            writer.write(frame(damaged_node()) + frame(bytes.fromhex("0801ba0100")))
            await super().reply(writer, messages[4:])

    async def check() -> None:
        async with DamagedCatalogGateway() as gateway:
            repository = seed(database, gateway.port)
            worker = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            async with running(worker) as task:
                await eventually(lambda: live_count(database) == 2)
                assert worker.health.radio_verified_at is not None
                assert worker.health.invalid == 2
                assert not task.done() and gateway.connections == 1
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_open_tcp_with_dead_radio_backend_expires_despite_unrelated_packets(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 0.15)

    async def check() -> None:
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            worker = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            noise_stop = asyncio.Event()
            noise: asyncio.Task[None] | None = None
            try:
                async with running(worker) as task:
                    await eventually(lambda: worker.health.radio_verified_at is not None)
                    verified = worker.health.radio_verified_at
                    assert verified is not None
                    gateway.backend_answers = False
                    noise = asyncio.create_task(gateway.noise(noise_stop))
                    await eventually(
                        lambda: (
                            len(
                                [
                                    item
                                    for item in gateway.outbound
                                    if item.variant == "want_config_id"
                                ]
                            )
                            >= 2
                        )
                    )
                    probe_seen = time.monotonic()
                    assert gateway.writers and not task.done()
                    await asyncio.wait_for(asyncio.shield(task), 18)
                    assert 14 <= time.monotonic() - probe_seen <= 18
                    assert worker.health.code == "radio_probe_timeout"
                    assert worker.health.radio_verified_at == verified
                    assert worker.health.failure_detected_at is not None
                    assert gateway.noise_sent > 100
                    await eventually(lambda: not gateway.writers)
                project(database)
                with database.session() as session:
                    coverage = list(
                        session.scalars(
                            select(SourceCoverageRow).where(
                                SourceCoverageRow.source_id == SOURCE,
                                SourceCoverageRow.state == "unknown",
                            )
                        )
                    )
                    assert any(
                        row.since <= verified and row.until >= worker.health.failure_detected_at
                        for row in coverage
                    )
                gateway.assert_safe_outbound()
            finally:
                noise_stop.set()
                if noise is not None:
                    await noise

    asyncio.run(check())


def test_wrong_identity_on_verified_stream_closes_and_initial_mismatch_admits_nothing(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            worker = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            async with running(worker) as task:
                await eventually(lambda: live_count(database) == 2)
                await gateway.send(
                    mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=PEER))
                )
                await asyncio.wait_for(asyncio.shield(task), 5)
                assert worker.health.code == "radio_identity_mismatch"
                await eventually(lambda: not gateway.writers)
            count = receipt_count(database)
            gateway.identity = PEER
            rejected = collector(
                database, repository.start_generation(SOURCE, 2), tmp_path / "spool"
            )
            async with running(rejected) as task:
                await asyncio.wait_for(asyncio.shield(task), 5)
                assert rejected.health.code == "radio_identity_mismatch"
            assert receipt_count(database) == count
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_endpoint_disappears_then_reappears_with_only_cached_state(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            first = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            async with running(first) as task:
                await eventually(lambda: live_count(database) == 2)
                await gateway.disappear()
                await asyncio.wait_for(asyncio.shield(task), 5)
                assert first.health.code == "disconnected"
            unavailable = collector(
                database, repository.start_generation(SOURCE, 2), tmp_path / "spool"
            )
            async with running(unavailable) as task:
                await asyncio.wait_for(asyncio.shield(task), 5)
                assert unavailable.health.code == "connect_failed"
            await gateway.listen()
            restored = collector(
                database, repository.start_generation(SOURCE, 2), tmp_path / "spool"
            )
            async with running(restored):
                await eventually(lambda: restored.health.radio_verified_at is not None)
                await eventually(
                    lambda: restored.spool.stats(SOURCE).records == 0 and restored.queue.empty()
                )
            workspace = project(database)
            assert workspace.statistics.logical_packets == workspace.statistics.receptions == 2
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_revoked_owner_closes_socket_and_cannot_admit_or_report_new_work(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        allowed = Event()
        allowed.set()
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            worker = collector(
                database, repository.start_generation(SOURCE, 2), tmp_path / "spool", allowed.is_set
            )
            async with running(worker) as task:
                await eventually(
                    lambda: (
                        live_count(database) == 2
                        and worker.queue.empty()
                        and worker.spool.stats(SOURCE).records == 0
                    )
                )
                with database.session() as session:
                    count = session.scalar(select(func.count()).select_from(CommittedWork))
                receipts = receipt_count(database)
                allowed.clear()
                await gateway.send(
                    gateway.live_packet(
                        portnums_pb2.NODEINFO_APP,
                        mesh_pb2.User(
                            id=f"!{PEER:08x}", long_name="After ownership loss"
                        ).SerializeToString(),
                        999,
                    )
                )
                await asyncio.wait_for(asyncio.shield(task), 3)
                await eventually(lambda: not gateway.writers)
                assert worker.health.code == "supervisor_ownership_lost"
                assert receipt_count(database) == receipts
                with database.session() as session:
                    assert session.scalar(select(func.count()).select_from(CommittedWork)) == count
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_cached_state_delayed_through_private_spool_remains_excluded(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            repository = seed(database, gateway.port)
            owned = True
            first = collector(
                database, repository.start_generation(SOURCE, 2), tmp_path / "spool", lambda: owned
            )
            # Receive needs ownership, but a separate spool-only phase must not
            # retain the fresh in-process admission optimization after restart.
            stop = asyncio.Event()
            task = asyncio.create_task(first.receive(stop))
            try:
                await eventually(lambda: first.queue.qsize() == 4)
            finally:
                stop.set()
                await asyncio.wait_for(task, 4)
            owned = False
            await first.capture_once()
            assert first.spool.stats(SOURCE).records == 4
            assert receipt_count(database) == 0
            second = collector(database, repository.start_generation(SOURCE, 2), tmp_path / "spool")
            await second.replay_once()
            assert second.spool.stats(SOURCE).records == 0
            with database.session() as session:
                receipts = list(session.scalars(select(IngestionReceiptRow)))
                assert len(receipts) == 4
                assert {row.ingest_class for row in receipts} == {"device_cache"}
                assert {row.origin_generation for row in receipts} == {1}
                assert {row.generation for row in receipts} == {2}
            workspace = project(database)
            assert workspace.statistics.receptions == workspace.statistics.logical_packets == 0
            assert workspace.statistics.excluded_observations == 4
            assert workspace.statistics.link_samples == 0
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_spawned_direct_child_is_replaced_after_kill_without_replaying_live_traffic(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway() as gateway:
            seed(database, gateway.port)
            config = Config(
                database.engine.url,
                "unused",
                fixture_mode=False,
                runtime_dir=tmp_path,
                observation_fingerprint_key_file=observation_key_file(tmp_path),
            )
            supervisor = SourceSupervisor(config, database)
            stop = Event()
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(supervisor.run, stop, poll_seconds=0.05)
                try:
                    await eventually(lambda: live_count(database) == 2, 15)
                    first = supervisor.children[SOURCE].process
                    pid = first.pid
                    assert pid is not None
                    count = receipt_count(database)
                    first.kill()
                    await eventually(
                        lambda: (
                            SOURCE in supervisor.children
                            and supervisor.children[SOURCE].process.pid != pid
                            and receipt_count(database) >= count + 4
                        ),
                        18,
                    )
                    with pytest.raises(ProcessLookupError):
                        os.kill(pid, 0)
                    with database.session() as session:
                        row = session.get(SourceConfigurationRow, SOURCE)
                        assert row is not None and row.generation == 2
                finally:
                    stop.set()
                    await asyncio.to_thread(future.result, 18)
            assert supervisor.children == {}
            await eventually(lambda: not gateway.writers)
            workspace = project(database)
            assert workspace.statistics.logical_packets == workspace.statistics.receptions == 2
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_spawned_direct_child_exits_when_parent_heartbeat_pipe_has_no_reader(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            source = seed(database, gateway.port).start_generation(SOURCE, 2)
            config = Config(
                database.engine.url,
                "unused",
                fixture_mode=False,
                runtime_dir=tmp_path,
                observation_fingerprint_key_file=observation_key_file(tmp_path),
            )
            with database.session() as session:
                schema = session.scalar(text("SELECT current_schema()"))
            assert isinstance(schema, str)
            context = multiprocessing.get_context("spawn")
            read, write = context.Pipe(duplex=False)
            gate = AdmissionGate()
            gate.set()
            process = context.Process(
                target=source_supervisor._child,  # pyright: ignore[reportPrivateUsage]
                args=(
                    config,
                    database.engine.url,
                    schema,
                    SOURCE,
                    2,
                    source.generation,
                    write,
                    gate,
                ),
            )
            try:
                process.start()
                write.close()
                await eventually(lambda: gateway.completed == 1, 12)
                assert process.is_alive()
                read.close()
                await eventually(lambda: not process.is_alive(), 6)
                process.join(1)
                assert process.exitcode == 0
                await eventually(lambda: not gateway.writers)
            finally:
                read.close()
                write.close()
                if process.is_alive():
                    process.kill()
                    process.join(5)
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_repeated_short_verified_sessions_back_off_then_stability_resets_contention(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = SupervisorClock()
    monkeypatch.setattr(source_supervisor, "time", clock)

    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            seed(database, gateway.port)
            supervisor = manual_supervisor(database, tmp_path)
            try:
                for generation, delay in ((1, 2), (2, 4), (3, 60)):
                    await reconcile_until(
                        supervisor,
                        lambda: (
                            SOURCE in supervisor.children
                            and supervisor.children[SOURCE].verified_once
                        ),
                    )
                    child = supervisor.children[SOURCE]
                    assert child.direct and child.subscribed_since is not None
                    assert clock.monotonic() - child.subscribed_since < 30
                    assert gateway.server is not None
                    gateway.server.close_clients()
                    await reconcile_until(supervisor, lambda: SOURCE not in supervisor.children)
                    assert supervisor.direct_flaps[SOURCE] == generation
                    remaining = supervisor.retry_at[SOURCE] - clock.monotonic()
                    assert delay - 1 <= remaining <= delay
                    with database.session() as session:
                        row = session.get(SourceConfigurationRow, SOURCE)
                        assert row is not None and row.generation == generation
                    # A real child and handshake are required for every flap;
                    # only the waiting policy clock is accelerated.
                    clock.advance(delay - 1)
                    supervisor.reconcile()
                    assert SOURCE not in supervisor.children
                    assert gateway.connections == generation
                    if generation < 3:
                        clock.advance(1.1)

                project(database)
                (observed,) = SourceService(
                    PostgresSourceRepository(database), None
                ).direct_sources()
                assert observed.health.state == "contended"
                assert observed.health.code == "radio_connection_flapping"
                clock.advance(1.1)
                await reconcile_until(
                    supervisor,
                    lambda: (
                        SOURCE in supervisor.children and supervisor.children[SOURCE].verified_once
                    ),
                )
                assert supervisor.direct_flaps[SOURCE] == 3
                fourth = supervisor.children[SOURCE]
                # Queue a current heartbeat after virtual stable time so a
                # healthy child is never mistaken for a heartbeat timeout.
                clock.advance(source_supervisor.STABLE_SUBSCRIBED_SECONDS + 1)
                await asyncio.sleep(0.25)
                supervisor.reconcile()
                assert supervisor.children[SOURCE] is fourth
                assert SOURCE not in supervisor.direct_flaps
                assert SOURCE not in supervisor.failures
                assert gateway.server is not None
                gateway.server.close_clients()
                await reconcile_until(supervisor, lambda: SOURCE not in supervisor.children)
                assert supervisor.direct_flaps[SOURCE] == supervisor.failures[SOURCE] == 1
                assert 1 <= supervisor.retry_at[SOURCE] - clock.monotonic() <= 2
                with database.session() as session:
                    work = list(
                        session.scalars(
                            select(CommittedWork).where(
                                CommittedWork.kind == "mqtt.source.health",
                            )
                        )
                    )
                    assert sum(row.payload["health"]["state"] == "contended" for row in work) == 1
                assert gateway.connections == 4
                gateway.assert_safe_outbound()
            finally:
                await stop_supervisor(supervisor)

    asyncio.run(check())


def test_radio_identity_file_lock_blocks_spawn_and_generation_until_owner_exits(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = SupervisorClock()
    monkeypatch.setattr(source_supervisor, "time", clock)

    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            seed(database, gateway.port)
            supervisor = manual_supervisor(database, tmp_path)
            context = multiprocessing.get_context("spawn")
            read, write = context.Pipe(duplex=False)
            release = context.Event()
            owner = context.Process(
                target=hold_radio_lock,
                args=(tmp_path / "radio-locks", write, release),
            )
            try:
                owner.start()
                write.close()
                assert await asyncio.to_thread(read.poll, 10)
                assert read.recv() == "locked"
                for _ in range(3):
                    supervisor.reconcile()
                    assert supervisor.children == {}
                    assert gateway.connections == 0
                    with database.session() as session:
                        row = session.get(SourceConfigurationRow, SOURCE)
                        assert row is not None and row.generation == 0
                    clock.advance(5.1)
                release.set()
                await asyncio.to_thread(owner.join, 5)
                assert owner.exitcode == 0
                await reconcile_until(
                    supervisor,
                    lambda: (
                        SOURCE in supervisor.children and supervisor.children[SOURCE].verified_once
                    ),
                )
                with database.session() as session:
                    row = session.get(SourceConfigurationRow, SOURCE)
                    assert row is not None and row.generation == 1
                assert gateway.connections == 1
                gateway.assert_safe_outbound()
            finally:
                release.set()
                if owner.is_alive():
                    owner.kill()
                    owner.join(5)
                read.close()
                write.close()
                await stop_supervisor(supervisor)

    asyncio.run(check())


def test_two_sources_cannot_enable_the_same_radio_via_different_endpoints(
    database: Database,
) -> None:
    seed(database, 9)
    service = SourceService(PostgresSourceRepository(database), None)
    (first,) = service.direct_sources()
    other = replace(
        first.settings, name="Other fictional endpoint", endpoint="127.0.0.2", enabled=False
    )
    saved = service.save_direct_source(other, "fixture", "other-save", source_id="other-source")
    with pytest.raises(SourceError) as raised:
        service.save_direct_source(
            replace(other, expected_node_id=f"!{LOCAL:08X}", enabled=True),
            "fixture",
            "other-enable",
            source_id=saved.id,
            revision=saved.revision,
        )
    assert raised.value.code == "radio_ownership_conflict" and raised.value.status == 409
    sources = service.direct_sources()
    assert sum(source.settings.enabled for source in sources) == 1
    assert next(source for source in sources if source.id == saved.id).revision == 1


def test_successful_repeated_probes_suppress_50_node_catalog_without_losing_live_packets(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CatalogGateway(FakeGateway):
        def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
            messages = super()._handshake(nonce)
            catalog: list[mesh_pb2.FromRadio] = []
            for number in range(50):
                node = mesh_pb2.NodeInfo(num=0x20000000 + number)
                node.user.id = f"!{node.num:08x}"
                node.user.long_name = f"Fictional node {number}"
                node.position.latitude_i = 420000000 + number * 100
                node.position.longitude_i = -830000000
                node.device_metrics.battery_level = 90
                catalog.append(mesh_pb2.FromRadio(node_info=node))
            invalid = mesh_pb2.NodeInfo(num=0x30000000)
            invalid.user.id = "!30000000"
            invalid.user.long_name = "Invalid\x01name"
            empty = mesh_pb2.NodeInfo(num=0x30000001)
            empty.device_metrics.SetInParent()
            catalog.extend(
                (mesh_pb2.FromRadio(node_info=invalid), mesh_pb2.FromRadio(node_info=empty))
            )
            live = self.live_packet(
                portnums_pb2.NODEINFO_APP,
                mesh_pb2.User(id=f"!{PEER:08x}", long_name="Live beside probe").SerializeToString(),
                2000 + self.completed,
            )
            # A queued cache packet without RF evidence must not turn every
            # otherwise fast probe into a coverage limitation.
            return [*messages[:4], *catalog, messages[5], messages[4], live]

    # The second probe has to wait until the first catalog is stored, also on a busy computer.
    monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 5)

    async def check() -> None:
        async with CatalogGateway(live_once=False) as gateway:
            source = seed(database, gateway.port).start_generation(SOURCE, 2)
            assert isinstance(source.settings, DirectSettings)
            worker = collector(
                database,
                replace(source, settings=replace(source.settings, ingress_per_second=1)),
                tmp_path,
            )
            async with running(worker):
                await eventually(
                    lambda: (
                        live_count(database) == 1
                        and worker.queue.empty()
                        and worker.spool.stats(SOURCE).records == 0
                    )
                )
                baseline = receipt_count(database)
                monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1.1)
                await eventually(
                    lambda: (
                        gateway.completed >= 6
                        and live_count(database) == gateway.completed
                        and worker.queue.empty()
                        and worker.spool.stats(SOURCE).records == 0
                    ),
                    20,
                )
                monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
                completed = gateway.completed
                assert receipt_count(database) == baseline + completed - 1
                assert worker.health.snapshot_suppressed >= (completed - 1) * 150
                assert worker.health.unusable_snapshots == completed * 2
                assert worker.health.dropped == worker.local_dropped == 0
                assert worker.spool.gaps() == ()
                assert worker.health.probe_duration_seconds is not None
                assert not worker.health.probe_active
                with database.session() as session:
                    assert (
                        session.scalar(
                            select(func.count())
                            .select_from(CommittedWork)
                            .where(CommittedWork.kind == "mqtt.source.gap")
                        )
                        or 0
                    ) == 0
                    health_rows = list(
                        session.scalars(
                            select(CommittedWork).where(
                                CommittedWork.kind == "mqtt.source.health",
                            )
                        )
                    )
                    assert not any(
                        row.payload["health"]["probe_coverage_limited"] for row in health_rows
                    )
                gateway.assert_safe_outbound()

    asyncio.run(check())


def test_slow_probe_and_untrusted_packet_time_are_visible_until_recovery(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SlowProbeGateway(FakeGateway):
        def __init__(self) -> None:
            super().__init__(live_once=False)
            self.release = asyncio.Event()

        async def reply(
            self, writer: asyncio.StreamWriter, messages: list[mesh_pb2.FromRadio]
        ) -> None:
            if self.completed == 0:
                await super().reply(writer, messages)
                return
            await super().reply(writer, messages[:4])
            await super().reply(
                writer,
                [
                    self.live_packet(
                        portnums_pb2.NODEINFO_APP,
                        mesh_pb2.User(
                            id=f"!{PEER:08x}", long_name="Heard during probe"
                        ).SerializeToString(),
                        3000,
                    )
                ],
            )
            await asyncio.wait_for(self.release.wait(), 5)
            await super().reply(writer, messages[4:])

    monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 0.2)

    async def check() -> None:
        async with SlowProbeGateway() as gateway:
            source = seed(database, gateway.port).start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path)
            async with running(worker):
                await eventually(
                    lambda: (
                        worker.health.probe_active
                        and worker.health.demotion_counts.get(
                            "configuration_cache_or_pending_probe", 0
                        )
                        >= 1
                    )
                )
                monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
                await worker.report()
                assert (
                    worker.health.state == "limited" and worker.health.code == "radio_probe_pending"
                )
                assert worker.health.probe_started_at is not None
                project(database)
                with database.session() as session:
                    assert (
                        session.scalar(
                            select(func.count())
                            .select_from(SourceCoverageRow)
                            .where(SourceCoverageRow.state == "limited")
                        )
                        or 0
                    ) >= 1
                gateway.release.set()
                await eventually(
                    lambda: (
                        not worker.health.probe_active
                        and worker.health.probe_duration_seconds is not None
                    )
                )
                old = gateway.live_packet(
                    portnums_pb2.NODEINFO_APP,
                    mesh_pb2.User(
                        id=f"!{PEER:08x}", long_name="Old reported time"
                    ).SerializeToString(),
                    3001,
                )
                old.packet.rx_time = 0
                await gateway.send(old)
                await eventually(lambda: worker.health.radio_time_untrusted)
                await worker.report()
                assert (
                    worker.health.state == "limited"
                    and worker.health.code == "radio_time_untrusted"
                )
                assert worker.health.demotion_counts["reception_predates_connection"] == 1
                assert live_count(database) == 0
                await gateway.send(
                    gateway.live_packet(
                        portnums_pb2.NODEINFO_APP,
                        mesh_pb2.User(
                            id=f"!{PEER:08x}", long_name="Current reported time"
                        ).SerializeToString(),
                        3002,
                    )
                )
                await eventually(
                    lambda: live_count(database) == 1 and not worker.health.radio_time_untrusted
                )
                await worker.report()
                assert worker.health.state == "connected"
                gateway.assert_safe_outbound()

    asyncio.run(check())


def test_connected_radio_neighbor_and_battery_reports_update_without_rf_receptions(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with FakeGateway(live_once=False) as gateway:
            source = seed(database, gateway.port).start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path)
            async with running(worker):
                await eventually(lambda: worker.health.radio_verified_at is not None)
                report = gateway.live_packet(
                    portnums_pb2.NEIGHBORINFO_APP,
                    mesh_pb2.NeighborInfo(
                        node_id=LOCAL, neighbors=[mesh_pb2.Neighbor(node_id=PEER, snr=-5)]
                    ).SerializeToString(),
                    4000,
                )
                setattr(report.packet, "from", LOCAL)
                await gateway.send(report)
                for index, battery in enumerate((90, 10), 1):
                    report = gateway.live_packet(
                        portnums_pb2.TELEMETRY_APP,
                        telemetry_pb2.Telemetry(
                            device_metrics=telemetry_pb2.DeviceMetrics(battery_level=battery)
                        ).SerializeToString(),
                        4000 + index,
                    )
                    setattr(report.packet, "from", LOCAL)
                    await gateway.send(report)

                def received() -> bool:
                    with database.session() as session:
                        return (
                            session.scalar(
                                select(func.count())
                                .select_from(IngestionReceiptRow)
                                .where(IngestionReceiptRow.ingest_class == "local_report")
                            )
                            == 3
                        )

                await eventually(received)
            workspace = project(database)
            assert workspace.statistics.receptions == workspace.statistics.logical_packets == 0
            assert len(workspace.links) == 1 and workspace.links[0].evidence == "reported_neighbor"
            with database.session() as session:
                rows = list(
                    session.scalars(
                        select(IngestionReceiptRow).where(
                            IngestionReceiptRow.ingest_class == "local_report"
                        )
                    )
                )
                assert all(
                    row.admitted_payload["rssi_dbm"] is None
                    and row.admitted_payload["snr_db"] is None
                    for row in rows
                )
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_stale_direct_health_clears_verified_wording_and_exposes_missing_heartbeat(
    database: Database,
) -> None:
    source = seed(database, 9).start_generation(SOURCE, 2)
    assert SourceRuntimeRepository(database).health(
        source, SourceHealth(state="connected", note="Radio session verified.")
    )
    project(database)
    with database.session() as session:
        row = session.get(SourceHealthRow, SOURCE)
        assert row is not None
        row.occurred_at = utc_now() - timedelta(seconds=91)
    (observed,) = SourceService(PostgresSourceRepository(database), None).direct_sources()
    assert observed.health.state == "unknown"
    assert observed.health.code == "collector_heartbeat_missing"
    assert "verified" not in observed.health.note.lower()


def test_simulated_day_of_fast_probes_keeps_coverage_row_count_constant(
    database: Database,
    tmp_path: Path,
) -> None:
    source = seed(database, 9).start_generation(SOURCE, 2)
    worker = collector(database, source, tmp_path)
    worker.transport_state = "connected"
    worker.health = replace(worker.health, probe_active=True, probe_coverage_limited=False)
    asyncio.run(worker.report())
    assert worker.health.state == "connected" and worker.health.probe_active
    project(database)
    with database.session() as session:
        baseline = session.scalar(select(func.count()).select_from(SourceCoverageRow))
    assert baseline is not None and baseline <= 3
    start = utc_now() + timedelta(seconds=1)
    # Replay a full day of minute-spaced successful health transitions. The
    # generic report above supplies the real computed state for a fast probe;
    # only the trusted fixture event timestamps are advanced here.
    with database.session() as session:
        for minute in range(1440):
            started = start + timedelta(minutes=minute)
            for active, elapsed in ((True, 0.0), (False, 0.01)):
                at = started + timedelta(seconds=elapsed)
                health = asdict(worker.health)
                health.update(
                    probe_active=active,
                    probe_started_at=started.isoformat(),
                    probe_duration_seconds=0.01,
                    radio_verified_at=(
                        started - timedelta(seconds=60) if active else at
                    ).isoformat(),
                )
                session.add(
                    CommittedWork(
                        id=uuid4(),
                        idempotency_key=f"synthetic.fast-probe:{minute}:{active}",
                        kind="mqtt.source.health",
                        created_at=at,
                        payload={
                            "source_id": SOURCE,
                            "generation": source.generation,
                            "revision": source.revision,
                            "health": health,
                            "occurred_at": at.isoformat(),
                        },
                    )
                )
    project(database)
    with database.session() as session:
        rows = list(session.scalars(select(SourceCoverageRow)))
        assert len(rows) == baseline
        assert max(row.until for row in rows) >= start + timedelta(hours=23, minutes=59)
        assert not any(row.state == "limited" for row in rows)
    workspace = PostgresObservationRepository(database).read_workspace(
        WorkspaceQuery(range=TimeRange(start, start + timedelta(days=1)))
    )
    assert len(workspace.coverage) <= baseline + 2


def test_quiet_probe_longer_than_one_second_marks_limited_coverage(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class QuietSlowGateway(FakeGateway):
        def __init__(self) -> None:
            super().__init__(live_once=False)
            self.release = asyncio.Event()

        async def reply(
            self, writer: asyncio.StreamWriter, messages: list[mesh_pb2.FromRadio]
        ) -> None:
            if self.completed == 0:
                await super().reply(writer, messages)
                return
            await super().reply(writer, messages[:4])
            await asyncio.wait_for(self.release.wait(), 5)
            await super().reply(writer, messages[4:])

    monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 0.1)

    async def check() -> None:
        async with QuietSlowGateway() as gateway:
            source = seed(database, gateway.port).start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path)
            async with running(worker):
                await eventually(lambda: worker.health.probe_active)
                assert not worker.health.probe_coverage_limited
                await eventually(lambda: worker.health.probe_coverage_limited, 3)
                assert (
                    worker.health.demotion_counts.get("configuration_cache_or_pending_probe", 0)
                    == 0
                )
                await worker.report()
                assert worker.health.state == "limited"
                project(database)
                with database.session() as session:
                    assert (
                        session.scalar(
                            select(func.count())
                            .select_from(SourceCoverageRow)
                            .where(SourceCoverageRow.state == "limited")
                        )
                        or 0
                    ) >= 1
                monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 1000)
                gateway.release.set()
                await eventually(lambda: not worker.health.probe_active)
                assert not worker.health.probe_coverage_limited
                assert worker.health.probe_duration_seconds is not None
                assert worker.health.probe_duration_seconds >= 1
            gateway.assert_safe_outbound()

    asyncio.run(check())


def test_ble_endpoint_lock_blocks_other_source_across_case_and_restart_until_sigkill(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = SupervisorClock()
    monkeypatch.setattr(source_supervisor, "time", clock)

    async def check() -> None:
        with database.session() as session:
            state = session.get(RuntimeState, 1)
            assert state is not None
            state.fixture_mode = False
            schema = session.scalar(text("SELECT current_schema()"))
        assert isinstance(schema, str)

        service = SourceService(PostgresSourceRepository(database), None)
        network = service.create_network("Fictional BLE mesh", "fixture", "ble-network")
        settings_a = DirectSettings(
            "Fictional BLE A", network.id, "ble", "aa:bb:cc:dd:ee:01", "!11111111"
        )
        settings_b = DirectSettings(
            "Fictional BLE B", network.id, "ble", "AA:BB:CC:DD:EE:01", "!22222222"
        )
        saved_a = service.save_direct_source(
            settings_a, "fixture", "ble-a-save", source_id="ble-source-a"
        )
        enabled_a = service.save_direct_source(
            replace(settings_a, enabled=True),
            "fixture",
            "ble-a-enable",
            source_id="ble-source-a",
            revision=saved_a.revision,
        )
        saved_b = service.save_direct_source(
            settings_b, "fixture", "ble-b-save", source_id="ble-source-b"
        )
        with pytest.raises(SourceError) as conflict:
            service.save_direct_source(
                replace(settings_b, enabled=True),
                "fixture",
                "ble-b-enable",
                source_id="ble-source-b",
                revision=saved_b.revision,
            )
        assert conflict.value.code == "radio_ownership_conflict"
        # Recreate a duplicate that was saved before this conflict was checked.
        with database.session() as session:
            legacy = session.get(SourceConfigurationRow, "ble-source-b")
            assert legacy is not None
            legacy.settings = asdict(replace(settings_b, enabled=True))

        repository = SourceRuntimeRepository(database)
        launched_a = repository.start_generation("ble-source-a", enabled_a.revision)
        child_config = Config(
            database.engine.url,
            "unused",
            fixture_mode=False,
            runtime_dir=tmp_path,
            observation_fingerprint_key_file=observation_key_file(tmp_path),
        )
        context = multiprocessing.get_context("spawn")
        read, write = context.Pipe(duplex=False)
        gate = AdmissionGate()
        gate.set()
        child_a = context.Process(
            target=source_supervisor._child,  # pyright: ignore[reportPrivateUsage]
            args=(
                child_config,
                database.engine.url,
                schema,
                "ble-source-a",
                enabled_a.revision,
                launched_a.generation,
                write,
                gate,
            ),
            kwargs={"providers": _holding_direct_providers()},
        )
        supervisor_first = manual_supervisor(database, tmp_path)
        supervisor_second = manual_supervisor(database, tmp_path)
        try:
            child_a.start()
            write.close()
            assert await asyncio.to_thread(read.poll, 12)
            assert read.recv() == ("heartbeat", "connected")
            assert child_a.is_alive()

            # The live child holds the case-normalized BLE address lock. Neither
            # this supervisor nor a fresh restarted supervisor may spawn
            # ble-source-b or advance its generation while ble-source-a runs.
            for _ in range(3):
                supervisor_first.admission.set()
                supervisor_first.reconcile()
                assert supervisor_first.children == {}
                with database.session() as session:
                    row_a = session.get(SourceConfigurationRow, "ble-source-a")
                    row_b = session.get(SourceConfigurationRow, "ble-source-b")
                    assert row_a is not None and row_a.generation == 1
                    assert row_b is not None and row_b.generation == 0
                clock.advance(5.1)

            # The refusal is visible instead of a missing collector heartbeat.
            project(database)
            blocked = next(row for row in service.direct_sources() if row.id == "ble-source-b")
            assert blocked.health.state == "failed"
            assert blocked.health.code == "source_lock_unavailable"

            # Preflight failures must not leak ble-source-b's other locks.
            for directory, key in (
                (tmp_path / "locks", "ble-source-b"),
                (tmp_path / "radio-locks", "!22222222"),
            ):
                descriptor = source_process_lock(directory, key)
                os.close(descriptor)

            supervisor_second.admission.set()
            supervisor_second.reconcile()
            assert supervisor_second.children == {}
            with database.session() as session:
                row_b = session.get(SourceConfigurationRow, "ble-source-b")
                assert row_b is not None and row_b.generation == 0

            # Disable ble-source-a so only ble-source-b takes over after SIGKILL.
            service.save_direct_source(
                replace(settings_a, enabled=False),
                "fixture",
                "ble-a-disable",
                source_id="ble-source-a",
                revision=enabled_a.revision,
            )
            pid = child_a.pid
            assert pid is not None
            os.kill(pid, signal.SIGKILL)
            await asyncio.to_thread(child_a.join, 5)
            assert child_a.exitcode == -signal.SIGKILL

            clock.advance(5.1)
            supervisor_second.admission.set()
            supervisor_second.reconcile()
            assert "ble-source-b" in supervisor_second.children

            def replacement_reached_policy_check() -> bool:
                supervisor_second.admission.set()
                with database.session() as session:
                    rows = list(
                        session.scalars(
                            select(CommittedWork).where(
                                CommittedWork.kind == "mqtt.source.health",
                            )
                        )
                    )
                return any(
                    row.payload["source_id"] == "ble-source-b"
                    and row.payload["health"]["code"] == "bluetooth_not_enabled"
                    for row in rows
                )

            await eventually(replacement_reached_policy_check, 12)
            with database.session() as session:
                row_b = session.get(SourceConfigurationRow, "ble-source-b")
                assert row_b is not None and row_b.generation == 1
        finally:
            if child_a.is_alive():
                child_a.kill()
                await asyncio.to_thread(child_a.join, 5)
            read.close()
            write.close()
            await stop_supervisor(supervisor_first)
            await stop_supervisor(supervisor_second)

    asyncio.run(check())
