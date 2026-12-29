"""A radio provider that the supervisor has never heard of gets complete supervision.

The provider and its radio are fictional. Processes are scripted, and no socket opens.
"""

import base64
import multiprocessing
import os
import pickle
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

import pytest
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.radio_runtime import RadioBinding, tcp_endpoint_lock_key
from bunnyui.domain.runtime_sources import RuntimeCheck, RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceHealth
from bunnyui.ports.plugins import ConfiguredSourceCollector
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProvider,
    SourceProviderRegistry,
    default_source_providers,
)
from bunnyui.runtime.source_supervisor import (
    AdmissionGate,
    SourceSupervisor,
    radio_lock_keys,
    source_process_lock,
)
from bunnyui.storage.database import Database
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui_meshcore import MANIFEST as MESHCORE_MANIFEST
from sqlalchemy.engine import URL

HOST, PORT, EPOCH = "gateway.invalid", 5000, "fictional-epoch"


@dataclass(frozen=True)
class BeaconSettings:
    """Settings of an invented protocol, deliberately unlike the built-in radio settings."""

    serial_number: str
    gateway: str = HOST
    gateway_port: int = PORT
    enabled: bool = True


type Settings = BeaconSettings | MeshCoreSettings


def beacon_binding(source: RuntimeSource) -> RadioBinding:
    settings = cast(object, source.settings)
    assert isinstance(settings, BeaconSettings)
    return RadioBinding(
        "beacon:" + settings.serial_number, "tcp", settings.gateway, settings.gateway_port
    )


def refuse_collector(_context: SourceCollectorContext) -> ConfiguredSourceCollector:
    raise AssertionError("a fenced child must not create a collector")


BEACON = SourceProvider(
    kind="beacon",
    manifest=replace(MESHCORE_MANIFEST, id="bunnyui.beacon", source_kind="beacon"),
    settings_type=BeaconSettings,
    collector_factory=refuse_collector,
    radio_binding=beacon_binding,
)
COMPANION = MeshCoreSettings(
    "Fictional companion",
    "fictional",
    "companion",
    "tcp",
    HOST.upper(),
    "a1" * 32,
    PORT,
    enabled=True,
)


def registry() -> SourceProviderRegistry:
    providers = default_source_providers()
    providers.register(BEACON)
    return providers


def runtime_source(
    settings: Settings, source_id: str = "beacon", generation: int = 1
) -> RuntimeSource:
    # Persistence of a new kind is a separate contract, so the stored type is narrower.
    return RuntimeSource(
        source_id,
        1,
        generation,
        "bunny-ui-" + source_id,
        cast(MqttSettings, settings),
        None,
        (),
        epoch=EPOCH,
    )


@dataclass
class FakeProcess:
    name: str
    providers: object
    alive: bool = True
    lingers: bool = False

    def start(self) -> None:
        pass

    def is_alive(self) -> bool:
        return self.alive

    def terminate(self) -> None:
        self.alive = self.alive and self.lingers

    def close(self) -> None:
        assert not self.alive


@dataclass
class FakePipe:
    messages: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def poll(self) -> bool:
        return bool(self.messages)

    def recv(self) -> tuple[str, str]:
        return self.messages.pop(0)

    def close(self) -> None:
        pass


@dataclass
class FakeSpawn:
    processes: list[FakeProcess] = field(default_factory=list[FakeProcess])
    pipes: list[FakePipe] = field(default_factory=list[FakePipe])

    def Pipe(self, *, duplex: bool) -> tuple[FakePipe, FakePipe]:
        assert duplex is False
        self.pipes.append(FakePipe())
        return self.pipes[-1], FakePipe()

    def Process(self, *, name: str, kwargs: Mapping[str, object], **_options: object) -> object:
        self.processes.append(FakeProcess(name, kwargs["providers"]))
        return self.processes[-1]


@dataclass
class FakeRepository:
    configured: dict[str, Settings]
    generations: dict[str, int] = field(default_factory=dict[str, int])
    reports: list[tuple[str, SourceHealth]] = field(default_factory=list[tuple[str, SourceHealth]])

    def inventory(self) -> tuple[tuple[str, int], ...]:
        return tuple((id, 1) for id, item in sorted(self.configured.items()) if item.enabled)

    def load(self, source_id: str, _revision: int, _generation: int | None = None) -> RuntimeSource:
        generation = self.generations.get(source_id, 0)
        return runtime_source(self.configured[source_id], source_id, generation)

    def start_generation(self, source_id: str, revision: int) -> RuntimeSource:
        self.generations[source_id] = self.generations.get(source_id, 0) + 1
        return self.load(source_id, revision)

    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        self.reports.append((source.id, health))
        return True

    def claim_checks(self, _owner: str, _limit: int) -> tuple[RuntimeCheck, ...]:
        return ()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@dataclass
class Harness:
    supervisor: SourceSupervisor
    repository: FakeRepository
    spawn: FakeSpawn
    clock: Clock

    def reconcile(self, seconds: float = 0) -> None:
        self.clock.now += seconds
        self.supervisor.admission.set()
        self.supervisor.reconcile()


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    config = Config(database.engine.url, "unused", fixture_mode=False, runtime_dir=tmp_path)
    supervisor = SourceSupervisor(config, database, registry())
    repository, spawn, clock = FakeRepository({}), FakeSpawn(), Clock()
    supervisor.repository = cast(SourceRuntimeRepository, repository)

    def get_context(_method: str) -> FakeSpawn:
        return spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_context)
    monkeypatch.setattr(source_supervisor, "time", clock)
    yield Harness(supervisor, repository, spawn, clock)
    database.dispose()


def test_registration_alone_supplies_the_name_locks_and_child_policy(harness: Harness) -> None:
    supervisor, repository = harness.supervisor, harness.repository
    repository.configured = {"a-beacon": BeaconSettings("one"), "b-companion": COMPANION}
    harness.reconcile()
    (process,) = harness.spawn.processes
    assert process.name == "bunny-ui-beacon-source"
    # The child fences itself with the same registry, not with a default one.
    assert process.providers is supervisor.providers
    child = supervisor.children["a-beacon"]
    assert child.direct
    assert child.radio_locks == ("beacon:one", tcp_endpoint_lock_key(HOST, PORT))

    # The unknown protocol and a built-in one fence each other on their shared gateway.
    process.lingers = True
    repository.configured["a-beacon"] = BeaconSettings("one", enabled=False)
    harness.reconcile(5.1)
    assert set(supervisor.stopping) == {"a-beacon"} and supervisor.children == {}
    assert repository.generations == {"a-beacon": 1}
    process.alive = False
    harness.reconcile(5.1)
    assert set(supervisor.children) == {"b-companion"}
    repository.configured["a-beacon"] = BeaconSettings("one")
    harness.reconcile(5.1)
    assert set(supervisor.children) == {"b-companion"}
    assert repository.generations == {"a-beacon": 1, "b-companion": 1}

    # Another port of the same gateway is independent.
    repository.configured["a-beacon"] = BeaconSettings("one", gateway_port=PORT + 1)
    harness.reconcile(5.1)
    assert set(supervisor.children) == {"a-beacon", "b-companion"}


@pytest.mark.parametrize("held", ["beacon:one", tcp_endpoint_lock_key(HOST, PORT)])
def test_a_lock_held_elsewhere_consumes_no_generation(
    harness: Harness, tmp_path: Path, held: str
) -> None:
    harness.repository.configured = {"a-beacon": BeaconSettings("one")}
    descriptor = source_process_lock(tmp_path / "radio-locks", held)
    try:
        harness.reconcile()
        assert harness.spawn.processes == [] and harness.repository.generations == {}
        ((source_id, health),) = harness.repository.reports
        assert (source_id, health.code) == ("a-beacon", "source_lock_unavailable")
    finally:
        os.close(descriptor)
    harness.reconcile(5.1)
    assert harness.repository.generations == {"a-beacon": 1}


def test_admission_lapse_and_repeated_session_loss_follow_radio_policy(harness: Harness) -> None:
    supervisor = harness.supervisor
    harness.repository.configured = {"a-beacon": BeaconSettings("one")}
    harness.reconcile()
    supervisor._fence_direct()  # pyright: ignore[reportPrivateUsage]
    assert supervisor.children == {} and set(supervisor.stopping) == {"a-beacon"}
    assert supervisor.failures == supervisor.direct_flaps == {}

    for _ in range(3):
        harness.reconcile(61)
        harness.spawn.pipes[-1].messages.append(("heartbeat", "connected"))
        harness.reconcile()
        harness.spawn.processes[-1].alive = False
        harness.reconcile()
    ((source_id, health),) = harness.repository.reports
    assert source_id == "a-beacon" and health.state == "contended"
    assert health.code == "radio_connection_flapping"
    # The binding supplies the transport. These settings have no such field.
    assert health.transport == "tcp"


def test_registry_with_a_custom_radio_provider_can_be_sent_to_a_child() -> None:
    providers = pickle.loads(pickle.dumps(registry()))
    source = runtime_source(BeaconSettings("one"))
    assert radio_lock_keys(source, providers) == radio_lock_keys(source, registry())
    assert providers.get("beacon") == BEACON


def test_a_provider_without_a_binding_stays_passive() -> None:
    providers = default_source_providers()
    providers.register(replace(BEACON, radio_binding=None))
    source = runtime_source(BeaconSettings("one"))
    assert providers.radio_binding(source) is None
    assert radio_lock_keys(source, providers) == ()


@pytest.mark.parametrize("held", ["beacon:one", tcp_endpoint_lock_key(HOST, PORT)])
def test_child_applies_the_custom_locks_before_it_creates_a_collector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    repository = FakeRepository({"beacon": BeaconSettings("one")}, {"beacon": 1})

    class FakeDatabase:
        def __init__(self, _url: URL, *, schema: str) -> None:
            assert schema == "public"

        def dispose(self) -> None:
            pass

    def get_repository(_database: object) -> FakeRepository:
        return repository

    monkeypatch.setattr(source_supervisor, "Database", FakeDatabase)
    monkeypatch.setattr(source_supervisor, "SourceRuntimeRepository", get_repository)
    observation_key = tmp_path / "observation-key"
    observation_key.write_text(base64.b64encode(b"b" * 32).decode("ascii"))
    observation_key.chmod(0o600)
    url = URL.create("postgresql+psycopg", host="127.0.0.1")
    config = Config(
        url,
        "unused",
        fixture_mode=False,
        runtime_dir=tmp_path,
        observation_fingerprint_key_file=observation_key,
    )
    gate = AdmissionGate()
    gate.set()
    read, write = multiprocessing.get_context("spawn").Pipe(duplex=False)
    descriptor = source_process_lock(tmp_path / "radio-locks", held)
    try:
        source_supervisor._child(  # pyright: ignore[reportPrivateUsage]
            config, url, "public", "beacon", 1, 1, write, gate, providers=registry()
        )
        assert read.poll(1) and read.recv() == ("failed", "source_failed")
        ((source_id, health),) = repository.reports
        assert (source_id, health.code) == ("beacon", "source_lock_unavailable")
        # The refused child released everything it had already acquired.
        os.close(source_process_lock(tmp_path / "locks", "beacon"))
    finally:
        os.close(descriptor)
        read.close()
