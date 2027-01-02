"""Actual PostgreSQL fencing, outage replay, and supervised child ownership."""

import asyncio
import base64
import hashlib
import json
import multiprocessing
import os
import signal
import socket
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from uuid import UUID

import aiomqtt
import pytest
from bunnyui.domain.ingestion import BrokerMessage, DecodeResult
from bunnyui.domain.observations import utc_now
from bunnyui.domain.secrets import SecretBinding
from bunnyui.domain.sources import MqttSettings, SourceError, SourceHealth
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.mqtt_source import QUEUE_CAPACITY, SourceCollector
from bunnyui.runtime.source_supervisor import (
    AdmissionGate,
    SourceSupervisor,
    send_heartbeat,
    source_process_lock,
)
from bunnyui.runtime.spool import ObservationSpool, SpoolError
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    ObservationHistoryRow,
    PacketKeyRow,
)
from bunnyui.storage.models import CommittedWork, RuntimeState, SourceProjection
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import RuntimeSource, SourceRuntimeRepository
from bunnyui.storage.source_tables import (
    NetworkRow,
    SourceCheckRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceGenerationRow,
)
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic_mqtt.generated.meshtastic import mesh_pb2, mqtt_pb2, portnums_pb2
from bunnyui_meshtastic_mqtt.transport import SubscriptionStatus, TransportStats
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from deploy.mqtt_fixture import BrokerFixture, load

pytestmark = pytest.mark.integration
OBSERVATION_KEY = bytes(range(32))


def read_admission(gate: AdmissionGate, pipe: Connection, *, repeat: bool) -> None:
    pipe.send(gate.is_set())
    while repeat:
        gate.is_set()


def test_killed_admission_reader_cannot_strand_supervisor_or_replacement() -> None:
    context = multiprocessing.get_context("spawn")
    gate = AdmissionGate()
    gate.set()
    read, write = context.Pipe(duplex=False)
    child = context.Process(target=read_admission, args=(gate, write), kwargs={"repeat": True})
    replacement = None
    try:
        child.start()
        assert read.poll(10) and read.recv() is True
        child.kill()
        child.join(5)
        assert not child.is_alive()
        gate.clear()
        assert not gate.is_set()
        gate.set()
        replacement = context.Process(
            target=read_admission, args=(gate, write), kwargs={"repeat": False}
        )
        replacement.start()
        assert read.poll(10) and read.recv() is True
        replacement.join(5)
        assert replacement.exitcode == 0
    finally:
        for process in (child, replacement):
            if process is not None and process.is_alive():
                process.kill()
                process.join(5)
        read.close()
        write.close()


def test_full_heartbeat_pipe_does_not_block_passive_collection() -> None:
    read, write = multiprocessing.get_context("spawn").Pipe(duplex=False)
    os.set_blocking(write.fileno(), False)
    try:
        with pytest.raises(BlockingIOError):
            for _ in range(10000):
                write.send(("heartbeat", "subscribed"))
        send_heartbeat(write, "subscribed")
    finally:
        read.close()
        write.close()


class DatabaseProxy:
    """Loopback-only byte forwarding that can sever this test's PG connections."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.enabled = Event()
        self.enabled.set()
        self.stop = Event()
        self.lock = Lock()
        self.streams: set[socket.socket] = set()
        self.threads: list[Thread] = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.local_port: int = self.listener.getsockname()[1]
        self.acceptor = Thread(target=self._accept, daemon=True)
        self.acceptor.start()

    def _accept(self) -> None:
        while not self.stop.is_set():
            try:
                client, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not self.enabled.is_set():
                client.close()
                continue
            try:
                upstream = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                upstream.settimeout(None)
            except OSError:
                client.close()
                continue
            with self.lock:
                self.streams.update((client, upstream))
            for incoming, outgoing in ((client, upstream), (upstream, client)):
                thread = Thread(target=self._copy, args=(incoming, outgoing), daemon=True)
                self.threads.append(thread)
                thread.start()

    def _copy(self, incoming: socket.socket, outgoing: socket.socket) -> None:
        try:
            while self.enabled.is_set() and not self.stop.is_set():
                data = incoming.recv(65536)
                if not data:
                    return
                outgoing.sendall(data)
        except OSError:
            return
        finally:
            for stream in (incoming, outgoing):
                with suppress(OSError):
                    stream.shutdown(socket.SHUT_RDWR)
                stream.close()
                with self.lock:
                    self.streams.discard(stream)

    def disable(self) -> None:
        self.enabled.clear()
        with self.lock:
            streams = tuple(self.streams)
        for stream in streams:
            with suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)
            stream.close()

    def close(self) -> None:
        self.stop.set()
        self.disable()
        self.listener.close()
        self.acceptor.join(2)
        for thread in self.threads:
            thread.join(2)


def seed(database: Database, *, enabled: bool = True) -> SourceRuntimeRepository:
    settings = MqttSettings(
        "Synthetic Source",
        "synthetic-network",
        "127.0.0.1",
        ("synthetic/2/e/#",),
        port=9,
        tls=False,
        allow_insecure=True,
        enabled=enabled,
    )
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = False
        session.add_all(
            [
                NetworkRow(id="synthetic-network", name="Synthetic Network", protocol="meshtastic"),
                NetworkRow(id="changed-network", name="Changed Network", protocol="meshtastic"),
            ]
        )
        session.flush()
        session.add(
            SourceConfigurationRow(
                id="synthetic-source",
                network_id=settings.network_id,
                revision=1,
                generation=0,
                client_id="bunny-ui-synthetic-source",
                settings=asdict(settings),
            )
        )
    return SourceRuntimeRepository(database)


def wire(at: int = 42) -> BrokerMessage:
    packet = mesh_pb2.MeshPacket(id=at, to=0xFFFFFFFF)
    setattr(packet, "from", 0x12345678)
    packet.decoded.portnum = portnums_pb2.NODEINFO_APP
    packet.decoded.payload = mesh_pb2.User(
        id="!12345678", long_name="Synthetic Node"
    ).SerializeToString()
    return BrokerMessage(
        "synthetic/2/e/Synthetic/!aabbccdd",
        mqtt_pb2.ServiceEnvelope(
            packet=packet, channel_id="Synthetic", gateway_id="!aabbccdd"
        ).SerializeToString(),
        utc_now(),
    )


def collector(database: Database, source: RuntimeSource, path: Path) -> SourceCollector:
    return SourceCollector(
        database,
        source,
        HpkeSecretOpener(MappingPrivateKeys({})),
        ObservationSpool(path, epoch=source.epoch),
        fingerprinter=HmacObservationFingerprinter(OBSERVATION_KEY, "fictional-v1"),
    )


def test_generation_start_and_health_are_fenced_without_visible_projection(
    database: Database,
) -> None:
    repository = seed(database)
    first = repository.start_generation("synthetic-source", 1)
    second = repository.start_generation("synthetic-source", 1)
    assert (first.generation, second.generation) == (1, 2)
    assert not repository.health(first, SourceHealth(state="subscribed"))
    assert repository.health(second, SourceHealth(state="subscribed", received=7))
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(SourceProjection)) == 0
        assert session.get(SourceGenerationRow, (first.id, 1)) is not None
        work = session.scalar(
            select(CommittedWork).where(CommittedWork.kind == "mqtt.source.health")
        )
        assert work is not None and work.payload["generation"] == 2
        assert work.payload["health"]["received"] == 7


def test_fixture_or_disabled_source_cannot_start_but_check_can_be_claimed(
    database: Database,
) -> None:
    repository = seed(database, enabled=False)
    now = utc_now()
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True
        session.add(
            SourceCheckRow(
                id="check-synthetic",
                source_id="synthetic-source",
                revision=1,
                created_at=now,
                expires_at=now + timedelta(seconds=60),
                result={"state": "queued", "code": None},
            )
        )
    assert repository.inventory() == ()
    with pytest.raises(SourceError):
        repository.start_generation("synthetic-source", 1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(repository.claim_checks, ["owner-one", "owner-two"]))
    assert sum(map(len, claims)) == 1
    index = 0 if claims[0] else 1
    check = claims[index][0]
    owner = ("owner-one", "owner-two")[index]
    assert repository.finish_check(check, owner, None)
    assert not repository.finish_check(check, owner, "check_failed")
    with database.session() as session:
        row = session.get(SourceCheckRow, check.id)
        assert row is not None and row.result["state"] == "queued"
        work = session.scalar(
            select(CommittedWork).where(CommittedWork.kind == "mqtt.source.check.finished")
        )
        assert work is not None and work.payload["state"] == "succeeded"


def test_stale_saved_revision_cannot_finish_a_check(database: Database) -> None:
    repository = seed(database, enabled=False)
    now = utc_now()
    with database.session() as session:
        session.add(
            SourceCheckRow(
                id="check-old",
                source_id="synthetic-source",
                revision=1,
                created_at=now,
                expires_at=now + timedelta(seconds=60),
                result={"state": "queued", "code": None},
            )
        )
    (check,) = repository.claim_checks("owner")
    with database.session() as session:
        row = session.get(SourceConfigurationRow, "synthetic-source")
        assert row is not None
        row.revision = 2
    assert not repository.finish_check(check, "owner", None)


def test_outage_replay_preserves_receipt_network_time_and_prior_generation(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    original = repository.start_generation("synthetic-source", 1)
    first = collector(database, original, tmp_path)
    incoming = wire()

    async def outage() -> None:
        await first.on_message(incoming)

        def fail(_delivery: object) -> None:
            raise SQLAlchemyError("fictional sensitive connection details")

        with monkeypatch.context() as scoped:
            scoped.setattr(first.ingestion, "append", fail)
            await first.drain_once()
        assert first.spool.stats(original.id).records == 1

    asyncio.run(outage())
    (old,) = first.spool.pending(original.id, original.generation)
    with database.session() as session:
        row = session.get(SourceConfigurationRow, original.id)
        assert row is not None
        row.revision = 2
        row.network_id = "changed-network"
        row.settings = {**row.settings, "network_id": "changed-network"}
    current = repository.start_generation(original.id, 2)
    recovered = collector(database, current, tmp_path)
    asyncio.run(recovered.drain_once())
    assert recovered.spool.stats(original.id).records == 0
    with database.session() as session:
        row = session.scalar(select(IngestionReceiptRow))
        assert row is not None and row.receipt_id == old.receipt_id
        assert row.origin_generation == 1 and row.generation == 2
        assert row.network_id == "synthetic-network" and row.ingest_class == "delayed"
        assert row.received_at == incoming.received_at


def test_commit_before_spool_ack_is_safe_to_retry(database: Database, tmp_path: Path) -> None:
    repository = seed(database)
    source = repository.start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)
    asyncio.run(worker.on_message(wire()))
    delivery = worker.queue.get_nowait()
    assert worker.spool.append(delivery)
    first = worker.ingestion.append(delivery)
    asyncio.run(worker.drain_once())
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 1
        assert session.get(CommittedWork, UUID(first.work_id)) is not None
    assert worker.spool.stats(source.id).records == 0


def test_genuine_delayed_conflict_is_isolated_before_the_next_receipt(
    database: Database, tmp_path: Path
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)

    async def check() -> None:
        await worker.on_message(wire(60))
        committed = worker.queue.get_nowait()
        worker.ingestion.append(committed)
        assert worker.spool.append(
            replace(committed, observation=replace(committed.observation, packet_id=61))
        )
        await worker.on_message(wire(62))
        await worker.drain_once()

    asyncio.run(check())
    with database.session() as session:
        receipts = list(session.scalars(select(IngestionReceiptRow)))
        assert {row.admitted_payload["packet_id"] for row in receipts} == {60, 62}
        assert all(row.ingest_class == "live" for row in receipts)
    assert worker.spool.stats(source.id).records == 0
    (gap,) = worker.spool.gaps()
    assert gap["reason"] == "receipt_conflict" and gap["count"] == 1
    assert gap["source_id"] == source.id


def test_decoded_identity_is_keyed_in_every_store_and_still_compares_across_transports(
    database: Database, tmp_path: Path
) -> None:
    repository = seed(database)
    with database.session() as session:
        first = session.get(SourceConfigurationRow, "synthetic-source")
        assert first is not None
        session.add(
            SourceConfigurationRow(
                id="second-source",
                network_id=first.network_id,
                revision=1,
                generation=0,
                client_id="bunny-ui-second-source",
                settings=first.settings,
            )
        )
    mqtt = collector(database, repository.start_generation("synthetic-source", 1), tmp_path)
    direct = collector(database, repository.start_generation("second-source", 1), tmp_path)

    def packet(body: bytes) -> mesh_pb2.MeshPacket:
        value = mesh_pb2.MeshPacket(id=70, to=0xFFFFFFFF, hop_start=3, hop_limit=3)
        setattr(value, "from", 0x12345678)
        value.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
        value.decoded.payload = body
        return value

    def message(body: bytes) -> BrokerMessage:
        envelope = mqtt_pb2.ServiceEnvelope(
            packet=packet(body), channel_id="Synthetic", gateway_id="!aabbccdd"
        )
        return replace(wire(), payload=envelope.SerializeToString(), received_at=utc_now())

    bodies = (b"fictional shared body", b"fictional changed body")

    async def check() -> None:
        await mqtt.on_message(message(bodies[0]))
        # Only transport classification differs from the direct session path.
        radio = decode_packet(
            packet(bodies[0]),
            utc_now(),
            receiver_id=0x87654321,
            channel="Synthetic",
            decoded_by_radio=True,
        ).observation
        assert radio is not None
        await direct.on_decoded(DecodeResult(replace(radio, connection="tcp")), radio.received_at)
        await mqtt.drain_once()
        await direct.drain_once()
        await mqtt.on_message(message(bodies[1]))
        await mqtt.drain_once()

    asyncio.run(check())
    with Projector(database) as projector:
        while projector.run_once():
            pass
    with database.session() as session:
        receipts = list(session.scalars(select(IngestionReceiptRow)))
        history = list(
            session.scalars(
                select(ObservationHistoryRow).order_by(ObservationHistoryRow.received_at)
            )
        )
        keys = list(session.scalars(select(PacketKeyRow)))
        assert len(receipts) == len(history) == 3 and len(keys) == 1
        assert len({row.logical_id for row in history}) == 1
        assert [row.payload["connection"] for row in history] == ["mqtt", "tcp", "mqtt"]
        assert ["suspected_collision" in row.notes for row in history] == [False, False, True]
        prints = [row.payload["fingerprint"] for row in history]
        assert prints[0] == prints[1] != prints[2]
        kind = "decoded_payload.hmac-sha256.v1:fictional-v1"
        assert {row.admitted_payload["fingerprint_kind"] for row in receipts} == {kind}
        assert {entry["kind"] for entry in keys[0].fingerprints} == {kind}
        stored = json.dumps(
            [
                [row.payload for row in receipts],
                [row.payload for row in history],
                keys[0].fingerprints,
                [row.payload for row in session.scalars(select(CommittedWork))],
            ]
        )
    for body in bodies:
        assert hashlib.sha256(body).hexdigest() not in stored
        assert body.decode() not in stored


def test_configured_source_without_its_observation_key_fails_before_collection(
    database: Database, tmp_path: Path
) -> None:
    seed(database)
    runtime = tmp_path / "runtime"
    config = Config(database.engine.url, "unused", fixture_mode=False, runtime_dir=runtime)
    supervisor = SourceSupervisor(config, database)
    stop = Event()

    def reported() -> bool:
        with database.session() as session:
            health = session.scalars(
                select(CommittedWork).where(CommittedWork.kind == "mqtt.source.health")
            )
            return any(
                row.payload["health"]["state"] == "failed"
                and row.payload["health"]["code"] == "observation_fingerprint_key_unavailable"
                for row in health
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(supervisor.run, stop, poll_seconds=0.05)
        try:
            eventually(reported, timeout=15)
        finally:
            stop.set()
        running.result(timeout=18)
    assert not (runtime / "spool").exists()
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 0


def test_callbacks_stay_bounded_and_received_count_is_not_double_counted(
    database: Database, tmp_path: Path
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)
    incoming = wire()

    async def check() -> None:
        await worker.on_status(
            SubscriptionStatus("subscribed", TransportStats(QUEUE_CAPACITY + 1, 0, 0))
        )
        for _ in range(QUEUE_CAPACITY + 1):
            await worker.on_message(incoming)

    asyncio.run(check())
    assert worker.queue.qsize() == QUEUE_CAPACITY and worker.local_dropped == 1
    assert worker.health.received == QUEUE_CAPACITY + 1
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 0


def test_report_exposes_effective_final_counters_and_only_finite_transport_code(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)

    async def check() -> None:
        await worker.on_message(wire())
        await worker.on_message(replace(wire(), payload=b"\xff"))
        assert worker.spool.append(worker.queue.get_nowait())
        await worker.on_status(
            SubscriptionStatus("subscribed", TransportStats(10, 8, 0), "rate_limited")
        )
        await worker.report()
        assert worker.health.state == "limited" and worker.transport_state == "subscribed"
        assert worker.health.code == "rate_limited"
        assert worker.health.received == 10
        assert worker.health.decoded == 1 and worker.health.invalid == 1
        assert worker.health.dropped == 8 and worker.health.spool_records == 1
        with database.session() as session:
            work = session.scalar(
                select(CommittedWork).where(CommittedWork.kind == "mqtt.source.health")
            )
            assert work is not None
            assert work.payload["health"]["code"] == "rate_limited"
            assert work.payload["health"]["dropped"] == worker.health.dropped
        await worker.on_status(SubscriptionStatus("stopped", TransportStats(10, 8, 0)))

        def unavailable(_source: RuntimeSource, _health: SourceHealth) -> bool:
            raise SQLAlchemyError("fictional upstream secret that must not become health")

        with monkeypatch.context() as scoped:
            scoped.setattr(worker.runtime, "health", unavailable)
            await worker.report()
        assert worker.health.state == "stopped" and worker.health.code is None
        assert worker.health.dropped == 8 and worker.health.spool_records == 1

    asyncio.run(check())


def test_private_file_lock_blocks_generation_change_before_process_start(
    database: Database, tmp_path: Path
) -> None:
    repository = seed(database)
    config = Config(database.engine.url, "unused", fixture_mode=False, runtime_dir=tmp_path)
    supervisor = SourceSupervisor(config, database)
    supervisor.admission.set()
    descriptor = source_process_lock(tmp_path / "locks", "synthetic-source")
    try:
        supervisor.reconcile()
        assert supervisor.children == {}
        with database.session() as session:
            row = session.get(SourceConfigurationRow, "synthetic-source")
            assert row is not None and row.generation == 0
    finally:
        os.close(descriptor)
    assert repository.inventory() == (("synthetic-source", 1),)


def test_supervisor_session_lock_excludes_second_instance_and_releases_on_stop(
    database: Database,
) -> None:
    config = Config(database.engine.url, "unused", fixture_mode=True)
    first, second = SourceSupervisor(config, database), SourceSupervisor(config, database)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first.run, stop, poll_seconds=0.05)
        try:
            deadline = time.monotonic() + 3
            while first.backend_pid is None and time.monotonic() < deadline:
                time.sleep(0.01)
            with pytest.raises(SourceError, match="supervisor_already_running"):
                second.run(Event())
        finally:
            stop.set()
        future.result(timeout=5)
    stopped = Event()
    stopped.set()
    second.run(stopped)


def test_supervisor_reacquires_a_fresh_lock_session_after_connection_loss(
    database: Database,
) -> None:
    config = Config(database.engine.url, "unused", fixture_mode=True)
    supervisor = SourceSupervisor(config, database)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(supervisor.run, stop, poll_seconds=0.05)
        try:
            deadline = time.monotonic() + 3
            while supervisor.backend_pid is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert supervisor.backend_pid is not None
            original_pid = supervisor.backend_pid
            with database.session() as session:
                assert session.scalar(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": supervisor.backend_pid}
                )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and supervisor.backend_pid == original_pid:
                time.sleep(0.01)
            assert supervisor.backend_pid != original_pid
            assert not future.done()
        finally:
            stop.set()
        future.result(timeout=5)


def prepared_broker_source(
    database: Database, tmp_path: Path
) -> tuple[Config, BrokerFixture, dict[str, Any], str]:
    metadata_path = os.environ.get("BUNNY_UI_TEST_MQTT_CONFIG")
    if not metadata_path:
        pytest.skip("owned loopback MQTT fixture configuration was not provided")
    fixture = load(Path(metadata_path))
    metadata = json.loads(fixture.connection_file.read_text())
    assert metadata["fixture_only"] is True and metadata["host"] == "127.0.0.1"
    seed(database)
    public, private = generate_key_pair()
    key_file, observation_key = tmp_path / "test-private-key", tmp_path / "test-observation-key"
    for path, raw in ((key_file, private), (observation_key, OBSERVATION_KEY)):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(base64.b64encode(raw))
    credentials = json.dumps(
        {
            "username": "subscriber",
            "password": (fixture.directory / "subscriber.password").read_text().strip(),
        }
    ).encode()
    sealed = HpkeSecretSealer("master-v1", public).seal(
        credentials, SecretBinding("mqtt_credentials", "source", "synthetic-source")
    )
    topic = fixture.prefix + "/runtime/2/e/Synthetic/!aabbccdd"
    with database.session() as session:
        row = session.get(SourceConfigurationRow, "synthetic-source")
        assert row is not None
        row.settings = {
            **row.settings,
            "port": metadata["port"],
            "topics": [fixture.prefix + "/runtime/2/e/#"],
        }
        row.secret_key_id, row.secret_ciphertext = sealed.key_id, sealed.ciphertext
    config = Config(
        database.engine.url,
        "unused",
        fixture_mode=False,
        runtime_dir=tmp_path / "runtime",
        master_private_key_file=key_file,
        observation_fingerprint_key_file=observation_key,
    )
    return config, fixture, metadata, topic


def eventually(predicate: Callable[[], bool], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("owned fixture condition did not complete within its deadline")


def publish_fixture(
    fixture: BrokerFixture, metadata: dict[str, Any], topic: str, ids: tuple[int, ...]
) -> None:
    async def publish() -> None:
        async with aiomqtt.Client(
            "127.0.0.1",
            metadata["port"],
            username="publisher",
            password=(fixture.directory / "publisher.password").read_text().strip(),
            identifier="fixture-runtime-publisher",
            timeout=3,
        ) as publisher:
            for packet_id in ids:
                await publisher.publish(topic, wire(packet_id).payload, qos=1)

    asyncio.run(publish())


def test_real_spawned_source_and_disabled_validation_have_distinct_ownership(
    database: Database, tmp_path: Path
) -> None:
    config, fixture, metadata, topic = prepared_broker_source(database, tmp_path)
    supervisor = SourceSupervisor(config, database)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(supervisor.run, stop, poll_seconds=0.05)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with database.session() as session:
                    ready = session.scalar(
                        select(CommittedWork.id).where(
                            CommittedWork.kind == "mqtt.source.health",
                            CommittedWork.payload["health"]["state"].astext == "subscribed",
                        )
                    )
                if ready is not None:
                    break
                if running.done():
                    running.result()
                time.sleep(0.05)
            else:
                raise AssertionError("owned spawned source did not subscribe")

            publish_fixture(fixture, metadata, topic, (42,))
            deadline = time.monotonic() + 5
            count = 0
            while time.monotonic() < deadline:
                with database.session() as session:
                    count = session.scalar(select(func.count()).select_from(IngestionReceiptRow))
                if count == 1:
                    break
                time.sleep(0.05)
            assert count == 1
        finally:
            stop.set()
        running.result(timeout=18)
    assert supervisor.children == {}
    with database.session() as session:
        health = list(
            session.scalars(select(CommittedWork).where(CommittedWork.kind == "mqtt.source.health"))
        )
        assert any(row.payload["health"]["state"] == "stopped" for row in health)
        receipt = session.scalar(select(IngestionReceiptRow))
        assert receipt is not None and receipt.ingest_class == "live"
        assert receipt.admitted_payload["node_claim"]["name"] == "Synthetic Node"
        assert "password" not in json.dumps(receipt.payload)
        source = session.get(SourceConfigurationRow, "synthetic-source")
        state = session.get(RuntimeState, 1)
        assert source is not None and state is not None
        source.revision = 2
        source.settings = {**source.settings, "enabled": False}
        state.fixture_mode = True
        now = utc_now()
        session.add(
            SourceCheckRow(
                id="check-real-disabled",
                source_id=source.id,
                revision=2,
                created_at=now,
                expires_at=now + timedelta(seconds=60),
                result={"state": "queued", "code": None},
            )
        )
    validation = SourceSupervisor(replace(config, fixture_mode=True), database)
    validation_stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(validation.run, validation_stop, poll_seconds=0.05)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with database.session() as session:
                    result = session.scalar(
                        select(CommittedWork).where(
                            CommittedWork.kind == "mqtt.source.check.finished"
                        )
                    )
                if result is not None:
                    assert result.payload["state"] == "succeeded"
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("owned saved-revision check did not complete")
        finally:
            validation_stop.set()
        running.result(timeout=18)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 1
        source = session.get(SourceConfigurationRow, "synthetic-source")
        assert source is not None and source.generation == 1
    logs = fixture.logs()
    assert "as bunny-ui-check-" in logs


def test_actual_database_proxy_outage_keeps_passive_collection_then_replays_and_revises(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, fixture, metadata, topic = prepared_broker_source(database, tmp_path)
    assert database.engine.url.host == "127.0.0.1" and database.engine.url.port is not None
    proxy = DatabaseProxy(database.engine.url.port)
    with database.session() as session:
        schema = session.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str)
    proxied = Database(database.engine.url.set(port=proxy.local_port), schema=schema)
    supervisor = SourceSupervisor(replace(config, database_url=proxied.engine.url), proxied)
    stop = Event()

    def receipts() -> int:
        with database.session() as session:
            return session.scalar(select(func.count()).select_from(IngestionReceiptRow)) or 0

    def subscribed() -> bool:
        child = supervisor.children.get("synthetic-source")
        return child is not None and child.subscribed_since is not None

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(supervisor.run, stop, poll_seconds=0.05)
            try:
                eventually(subscribed)
                original = supervisor.children["synthetic-source"].process.pid
                assert original is not None
                epoch = SourceRuntimeRepository(database).epoch()
                spool = (
                    ObservationSpool(config.runtime_dir / "spool", epoch=epoch)
                    if config.runtime_dir
                    else None
                )
                assert spool is not None
                publish_fixture(fixture, metadata, topic, (100,))
                eventually(lambda: receipts() == 1)
                # Every receipt is spooled before admission and removed only after its commit
                # returns. An empty spool after the visible commit proves acknowledgment.
                eventually(lambda: spool.stats("synthetic-source").records == 0)
                proxy.disable()
                eventually(lambda: not supervisor.admission.is_set())
                assert not running.done()
                assert supervisor.children["synthetic-source"].process.pid == original
                since = utc_now()
                publish_fixture(fixture, metadata, topic, tuple(range(101, 111)))
                eventually(lambda: spool.stats("synthetic-source").records == 10)
                # A QoS 1 publish confirms broker acceptance, not subscriber receipt.
                # Only the spooled records prove that all receive callbacks have run.
                pending = spool.pending("synthetic-source", 1)
                until = utc_now()
                captured: dict[str, datetime] = {
                    item.receipt_id: item.observation.received_at for item in pending
                }
                assert len(pending) == len(captured) == 10
                assert {item.observation.packet_id for item in pending} == set(range(101, 111))
                assert all(
                    item.source_id == "synthetic-source"
                    and item.network_id == "synthetic-network"
                    and item.origin_generation == 1
                    and item.restore_epoch == epoch
                    for item in pending
                )
                assert all(since <= received_at <= until for received_at in captured.values())
                # Reading is not acknowledgment, and receipt keys and times stay stable.
                assert spool.pending("synthetic-source", 1) == pending
                assert spool.stats("synthetic-source").records == 10
                assert receipts() == 1 and not supervisor.admission.is_set()
                with database.session() as session:
                    row = session.get(SourceConfigurationRow, "synthetic-source")
                    assert row is not None and row.generation == 1
                proxy.enabled.set()
                eventually(lambda: supervisor.admission.is_set())
                eventually(lambda: receipts() == 11)
                assert supervisor.children["synthetic-source"].process.pid == original
                with database.session() as session:
                    replayed = list(
                        session.scalars(
                            select(IngestionReceiptRow).where(
                                IngestionReceiptRow.ingest_class == "delayed"
                            )
                        )
                    )
                    assert len(replayed) == 10
                    persisted: dict[str, datetime] = {
                        receipt.receipt_id: receipt.received_at for receipt in replayed
                    }
                    assert persisted == captured
                    assert all(
                        receipt.source_id == "synthetic-source"
                        and receipt.network_id == "synthetic-network"
                        and receipt.origin_generation == 1
                        and receipt.generation == 1
                        for receipt in replayed
                    )
                    assert all(since <= receipt.received_at <= until for receipt in replayed)
                    row = session.get(SourceConfigurationRow, "synthetic-source")
                    assert row is not None
                    row.revision = 2
                    row.settings = {**row.settings, "name": "Revised Synthetic Source"}
                supervisor.failures["synthetic-source"] = 6

                def revised() -> bool:
                    child = supervisor.children.get("synthetic-source")
                    return (
                        child is not None and child.revision == 2 and child.process.pid != original
                    )

                eventually(revised, timeout=4)
                with pytest.raises(ProcessLookupError):
                    os.kill(original, 0)
                eventually(subscribed)
                child = supervisor.children["synthetic-source"]
                supervisor.failures["synthetic-source"] = 6
                child.subscribed_since = time.monotonic() - 31
                eventually(lambda: "synthetic-source" not in supervisor.failures)
                frozen = child.process.pid
                assert frozen is not None
                monkeypatch.setattr(source_supervisor, "SHUTDOWN_TIMEOUT", 0.05)
                os.kill(frozen, signal.SIGSTOP)
                child.heartbeat = time.monotonic() - source_supervisor.HEARTBEAT_TIMEOUT - 1

                def replaced_hung() -> bool:
                    latest = supervisor.children.get("synthetic-source")
                    if latest is child:
                        # A heartbeat queued before SIGSTOP may have just been drained.
                        child.heartbeat = time.monotonic() - source_supervisor.HEARTBEAT_TIMEOUT - 1
                        return False
                    return latest is not None and latest.process.pid != frozen

                eventually(replaced_hung, timeout=10)
                with pytest.raises(ProcessLookupError):
                    os.kill(frozen, 0)
                assert not running.done()
            finally:
                stop.set()
                proxy.enabled.set()
            running.result(timeout=18)
    finally:
        stop.set()
        proxied.dispose()
        proxy.close()


def test_capacity_wait_refreshes_and_revision_race_stays_local(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    with database.session() as session:
        first = session.get(SourceConfigurationRow, "synthetic-source")
        assert first is not None
        session.add(
            SourceConfigurationRow(
                id="z-waiting",
                network_id=first.network_id,
                revision=1,
                generation=0,
                client_id="waiting-client",
                settings=first.settings,
            )
        )
    supervisor = SourceSupervisor(
        Config(database.engine.url, "unused", fixture_mode=False, runtime_dir=tmp_path), database
    )
    supervisor.admission.set()
    monkeypatch.setattr(source_supervisor, "MAX_ACTIVE_SOURCES", 1)
    descriptor = source_process_lock(tmp_path / "locks", "synthetic-source")
    try:
        supervisor.reconcile()
        assert supervisor.waiting["z-waiting"][0] == 1
        supervisor.waiting["z-waiting"] = (1, time.monotonic() - 31)
        original_load = repository.load

        def racing(source_id: str, revision: int, generation: int | None = None) -> RuntimeSource:
            if source_id == "z-waiting":
                raise SourceError("source_superseded", 409)
            return original_load(source_id, revision, generation)

        with monkeypatch.context() as scoped:
            scoped.setattr(supervisor.repository, "load", racing)
            supervisor.reconcile()
        supervisor.reconcile()
        with database.session() as session:
            work = list(
                session.scalars(
                    select(CommittedWork).where(
                        CommittedWork.kind == "mqtt.source.health",
                        CommittedWork.payload["source_id"].astext == "z-waiting",
                    )
                )
            )
        assert len(work) == 2
        assert all(row.payload["health"]["state"] == "capacity_wait" for row in work)
    finally:
        os.close(descriptor)


def test_disabled_source_gap_acknowledges_only_after_actual_projection(
    database: Database, tmp_path: Path
) -> None:
    repository = seed(database, enabled=False)
    source = repository.load("synthetic-source", 1)
    worker = collector(database, source, tmp_path)

    async def prepare() -> None:
        await worker.on_message(wire())
        item = worker.queue.get_nowait()
        assert worker.spool.append(item)
        worker.spool.quarantine(item)

    asyncio.run(prepare())
    (gap,) = worker.spool.gaps()
    assert not repository.submit_gap(gap)
    assert not repository.submit_gap(gap)
    assert worker.spool.gaps() == (gap,)
    with Projector(database) as projector:
        assert projector.run_once() == 1
    assert repository.submit_gap(gap)
    worker.spool.acknowledge_gap(gap["gap_id"])
    assert worker.spool.gaps() == ()
    with database.session() as session:
        coverage = session.scalar(
            select(SourceCoverageRow).where(SourceCoverageRow.source_id == source.id)
        )
        assert coverage is not None and coverage.dropped_count == 1
        assert coverage.since.isoformat() == gap["since"]
        assert coverage.until.isoformat() == gap["until"]


def test_real_sqlite_full_and_lock_timeout_keep_unspooled_head_for_retry(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)
    worker.spool.lock_timeout = 0.02

    async def prepare() -> None:
        for packet_id in range(20):
            await worker.on_message(wire(packet_id))

    asyncio.run(prepare())
    connect = sqlite3.connect
    with connect(worker.spool.path) as control:
        page_count = control.execute("PRAGMA page_count").fetchone()[0]

    def limited_connect(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        connection = connect(worker.spool.path, timeout=0.02, isolation_level="IMMEDIATE")
        connection.execute(f"PRAGMA max_page_count={page_count}")
        return connection

    with monkeypatch.context() as scoped:
        scoped.setattr(sqlite3, "connect", limited_connect)
        with pytest.raises(SpoolError):
            asyncio.run(worker.capture_once())
    assert worker.pending_spool is not None
    retained = worker.pending_spool.receipt_id
    with connect(worker.spool.path) as blocker:
        blocker.execute("BEGIN EXCLUSIVE")
        with pytest.raises(SpoolError):
            asyncio.run(worker.capture_once())
        assert worker.pending_spool is not None and worker.pending_spool.receipt_id == retained
        blocker.rollback()
    asyncio.run(worker.capture_once())
    assert worker.pending_spool is None and worker.queue.empty()
    assert worker.spool.stats(source.id).records == 20
    assert worker.local_dropped == 0


def test_unknown_spooled_origin_is_quarantined_before_fresh_admission(
    database: Database, tmp_path: Path
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)

    async def check() -> None:
        await worker.on_message(wire(50))
        old = worker.queue.get_nowait()
        assert worker.spool.append(replace(old, origin_generation=20))
        await worker.on_message(wire(51))
        await worker.drain_once()

    asyncio.run(check())
    with database.session() as session:
        receipt = session.scalar(select(IngestionReceiptRow))
        assert receipt is not None and receipt.admitted_payload["packet_id"] == 51
        assert session.scalar(select(func.count()).select_from(IngestionReceiptRow)) == 1
    (gap,) = worker.spool.gaps()
    assert gap["count"] == 1 and gap["reason"] == "restore_quarantine"


def test_queue_loss_survives_sqlite_unavailability_through_committed_gap(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = seed(database).start_generation("synthetic-source", 1)
    worker = collector(database, source, tmp_path)
    worker.spool.lock_timeout = 0.02

    async def overflow() -> None:
        for _ in range(QUEUE_CAPACITY + 1):
            await worker.on_message(wire())

    asyncio.run(overflow())
    assert worker.local_dropped == 1
    with sqlite3.connect(worker.spool.path) as blocker:
        blocker.execute("BEGIN EXCLUSIVE")
        submit = worker.runtime.submit_gap

        def lost_ack(payload: dict[str, Any]) -> bool:
            submit(payload)
            raise SQLAlchemyError("fictional lost commit acknowledgement")

        with monkeypatch.context() as scoped:
            scoped.setattr(worker.runtime, "submit_gap", lost_ack)
            asyncio.run(worker.flush_losses())
        assert worker.losses["queue_full"][2] == 1
        asyncio.run(worker.flush_losses())
        assert worker.losses["queue_full"][2] == 1
        with Projector(database) as projector:
            assert projector.run_once() == 1
        asyncio.run(worker.flush_losses())
        blocker.rollback()
    assert worker.losses == {}
    with database.session() as session:
        gap = session.scalar(select(CommittedWork).where(CommittedWork.kind == "mqtt.source.gap"))
        assert gap is not None and gap.payload["count"] == 1
        assert gap.payload["reason"] == "queue_full"


def test_recovered_supervisor_yields_children_to_another_database_lock_owner(
    database: Database, tmp_path: Path
) -> None:
    config, fixture, _metadata, _topic = prepared_broker_source(database, tmp_path)
    assert database.engine.url.port is not None
    proxy = DatabaseProxy(database.engine.url.port)
    with database.session() as session:
        schema = session.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str)
    proxied = Database(database.engine.url.set(port=proxy.local_port), schema=schema)
    first = SourceSupervisor(replace(config, database_url=proxied.engine.url), proxied)
    second = SourceSupervisor(config, database)
    first_stop, second_stop = Event(), Event()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_running = pool.submit(first.run, first_stop, poll_seconds=0.05)
            second_running = None
            try:
                eventually(
                    lambda: (
                        "synthetic-source" in first.children
                        and first.children["synthetic-source"].subscribed_since is not None
                    )
                )
                original = first.children["synthetic-source"].process.pid
                assert original is not None
                proxy.disable()
                eventually(lambda: not first.admission.is_set())
                second_running = pool.submit(second.run, second_stop, poll_seconds=0.05)
                eventually(second.admission.is_set)
                assert second.children == {}
                with database.session() as session:
                    source = session.get(SourceConfigurationRow, "synthetic-source")
                    assert source is not None and source.generation == 1
                proxy.enabled.set()
                with pytest.raises(SourceError, match="supervisor_ownership_lost"):
                    first_running.result(timeout=8)
                assert first.children == {}
                with pytest.raises(ProcessLookupError):
                    os.kill(original, 0)
                eventually(lambda: "synthetic-source" in second.children, timeout=8)
                with database.session() as session:
                    source = session.get(SourceConfigurationRow, "synthetic-source")
                    assert source is not None and source.generation == 2
            finally:
                first_stop.set()
                second_stop.set()
                proxy.enabled.set()
            assert second_running is not None
            second_running.result(timeout=18)
    finally:
        proxied.dispose()
        proxy.close()
    assert "as bunny-ui-synthetic-source" in fixture.logs()
