"""Radio fencing, host opt-ins, and recovery authority shared by both protocols."""

import asyncio
import os
import socket
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.radio_runtime import tcp_endpoint_lock_key
from bunnyui.domain.runtime_sources import RuntimeCheck, RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceError, SourceHealth
from bunnyui.runtime import meshcore_source, source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.source_providers import SourceCollectorContext, default_source_providers
from bunnyui.runtime.source_supervisor import (
    AdmissionGate,
    SourceSupervisor,
    ble_endpoint_lock_key,
    radio_lock_keys,
    source_process_lock,
)
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import Database
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui_meshcore.transport import LinkHealth, MeshCoreLink
from bunnyui_radio_io.errors import TransportError
from sqlalchemy.engine import URL

KEY, OTHER_KEY = "a1" * 32, "b2" * 32
ADDRESS, SERIAL = "AA:BB:CC:DD:EE:01", "/dev/fictional-radio"
EPOCH = "fictional-epoch"
type Settings = MqttSettings | DirectSettings | MeshCoreSettings


def meshcore(**changes: Any) -> MeshCoreSettings:
    values: dict[str, Any] = {
        "name": "Fictional companion",
        "network_id": "fictional-meshcore",
        "source_type": "companion",
        "transport": "ble",
        "endpoint": ADDRESS,
        "expected_public_key": KEY,
        "enabled": True,
        **changes,
    }
    return MeshCoreSettings(**values)


DIRECT = DirectSettings(
    "Fictional radio", "fictional-meshtastic", "ble", ADDRESS.lower(), "!11223344", enabled=True
)
MQTT = MqttSettings(
    "Fictional feed", "fictional-meshtastic", "broker.invalid", ("fictional/#",), enabled=True
)


def runtime_source(settings: Settings, source_id: str = "fictional-source") -> RuntimeSource:
    return RuntimeSource(source_id, 1, 1, "bunny-ui-" + source_id, settings, None, (), epoch=EPOCH)


@dataclass
class FakeProcess:
    name: str
    alive: bool = True
    terminated: bool = False
    # A stopping radio can outlive its request to exit.
    lingers: bool = False

    def start(self) -> None:
        pass

    def is_alive(self) -> bool:
        return self.alive

    def terminate(self) -> None:
        self.terminated = True
        self.alive = self.lingers

    def close(self) -> None:
        assert not self.alive


class FakePipe:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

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

    def Process(self, *, name: str, **_options: object) -> FakeProcess:
        self.processes.append(FakeProcess(name))
        return self.processes[-1]


@dataclass
class FakeRepository:
    configured: dict[str, Settings]
    generations: dict[str, int] = field(default_factory=dict[str, int])
    reports: list[tuple[str, SourceHealth]] = field(default_factory=list[tuple[str, SourceHealth]])

    def inventory(self) -> tuple[tuple[str, int], ...]:
        return tuple((id, 1) for id, item in sorted(self.configured.items()) if item.enabled)

    def load(self, source_id: str, _revision: int, _generation: int | None = None) -> RuntimeSource:
        return replace(
            runtime_source(self.configured[source_id], source_id),
            generation=self.generations.get(source_id, 0),
        )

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
def database() -> Iterator[Database]:
    """Supply an engine that no test here connects."""
    result = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    yield result
    result.dispose()


@pytest.fixture
def harness(tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch) -> Harness:
    config = Config(database.engine.url, "unused", fixture_mode=False, runtime_dir=tmp_path)
    supervisor = SourceSupervisor(config, database)
    repository, spawn, clock = FakeRepository({}), FakeSpawn(), Clock()
    supervisor.repository = cast(SourceRuntimeRepository, repository)

    def get_context(_method: str) -> FakeSpawn:
        return spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_context)
    monkeypatch.setattr(source_supervisor, "time", clock)
    return Harness(supervisor, repository, spawn, clock)


def test_lock_keys_share_the_bluetooth_namespace_but_never_identities() -> None:
    companion = radio_lock_keys(runtime_source(meshcore(endpoint=ADDRESS.lower())))
    radio = radio_lock_keys(runtime_source(DIRECT))
    assert companion == ("meshcore:" + KEY, ble_endpoint_lock_key(ADDRESS))
    assert radio == ("!11223344", ble_endpoint_lock_key(ADDRESS))
    serial = meshcore(source_type="repeater_log", transport="serial", endpoint=SERIAL)
    assert radio_lock_keys(runtime_source(serial)) == ("meshcore:" + KEY,)
    assert radio_lock_keys(runtime_source(MQTT)) == ()


def test_tcp_lock_keys_share_one_host_and_port_without_resolving_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_arguments: object, **_options: object) -> None:
        raise AssertionError("a lock key must not depend on name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "gethostbyname", forbidden)
    direct = replace(DIRECT, transport="tcp", endpoint="GATEWAY.invalid", port=5000)
    companion = meshcore(transport="tcp", endpoint="gateway.invalid", port=5000)
    endpoint = tcp_endpoint_lock_key("Gateway.INVALID", 5000)
    assert radio_lock_keys(runtime_source(direct)) == ("!11223344", endpoint)
    assert radio_lock_keys(runtime_source(companion)) == ("meshcore:" + KEY, endpoint)
    for distinct in (
        replace(companion, port=5001),
        replace(companion, endpoint="other.invalid"),
        replace(companion, endpoint="127.0.0.1"),
    ):
        assert endpoint not in radio_lock_keys(runtime_source(distinct))
    ipv6 = replace(companion, endpoint="2001:DB8::1")
    assert radio_lock_keys(runtime_source(ipv6))[1] == tcp_endpoint_lock_key("2001:db8::1", 5000)


DIRECT_TCP = replace(DIRECT, transport="tcp", endpoint="GATEWAY.invalid", port=5000)
COMPANION_TCP = meshcore(transport="tcp", endpoint="gateway.invalid", port=5000)
OTHER_COMPANION_TCP = replace(COMPANION_TCP, expected_public_key=OTHER_KEY)
OTHER_DIRECT_TCP = replace(DIRECT_TCP, endpoint="gateway.invalid", expected_node_id="!55667788")


@pytest.mark.parametrize(
    ("owner", "successor"),
    [
        (DIRECT_TCP, COMPANION_TCP),
        (COMPANION_TCP, DIRECT_TCP),
        (COMPANION_TCP, OTHER_COMPANION_TCP),
        (DIRECT_TCP, OTHER_DIRECT_TCP),
        # One radio that moves to another transport is fenced by its identity.
        (COMPANION_TCP, meshcore()),
    ],
)
def test_successor_waits_for_a_lingering_owner_of_its_gateway_or_radio(
    harness: Harness, owner: Settings, successor: Settings
) -> None:
    repository = harness.repository
    repository.configured = {"a-owner": owner, "b-successor": replace(successor, enabled=False)}
    harness.reconcile()
    assert set(harness.supervisor.children) == {"a-owner"}
    (process,) = harness.spawn.processes
    process.lingers = True

    # The scripted owner holds no file lock, exactly like a child that is still starting.
    repository.configured = {"a-owner": replace(owner, enabled=False), "b-successor": successor}
    for _ in range(2):
        harness.reconcile(5.1)
        assert process.terminated and set(harness.supervisor.stopping) == {"a-owner"}
        assert harness.supervisor.children == {} and harness.spawn.processes == [process]
        assert repository.generations == {"a-owner": 1}
    assert [(id, health.code) for id, health in repository.reports] == [
        ("b-successor", "source_lock_unavailable")
    ]

    process.alive = False
    harness.reconcile(5.1)
    assert harness.supervisor.stopping == {}
    assert set(harness.supervisor.children) == {"b-successor"}
    assert repository.generations == {"a-owner": 1, "b-successor": 1}


def test_different_ports_of_one_gateway_run_at_the_same_time(harness: Harness) -> None:
    harness.repository.configured = {
        "a-direct": replace(DIRECT_TCP, port=4403),
        "b-companion": COMPANION_TCP,
        "c-companion": replace(OTHER_COMPANION_TCP, port=5001),
        "d-direct": replace(OTHER_DIRECT_TCP, port=4404),
    }
    harness.reconcile()
    assert set(harness.supervisor.children) == set(harness.repository.configured)
    assert harness.repository.reports == []


def test_either_protocol_waits_until_the_other_releases_the_same_bluetooth_radio(
    harness: Harness,
) -> None:
    repository = harness.repository
    repository.configured = {"a-direct": DIRECT, "b-meshcore": meshcore(), "c-mqtt": MQTT}
    harness.reconcile()
    assert set(harness.supervisor.children) == {"a-direct", "c-mqtt"}
    assert [process.name for process in harness.spawn.processes] == [
        "bunny-ui-direct-source",
        "bunny-ui-mqtt-source",
    ]
    assert [(id, health.code) for id, health in repository.reports] == [
        ("b-meshcore", "source_lock_unavailable")
    ]

    # Disabling the owner is not enough while its process still runs.
    owner = harness.spawn.processes[0]
    owner.lingers = True
    repository.configured["a-direct"] = replace(DIRECT, enabled=False)
    harness.reconcile(5.1)
    assert owner.terminated and "b-meshcore" not in repository.generations
    owner.alive = False
    harness.reconcile(5.1)
    child = harness.supervisor.children["b-meshcore"]
    assert child.direct and child.radio_locks == ("meshcore:" + KEY, "ble:" + ADDRESS)
    assert harness.spawn.processes[-1].name == "bunny-ui-meshcore-source"

    # The reverse direction is fenced by the same address.
    repository.configured["a-direct"] = DIRECT
    harness.reconcile(5.1)
    assert "a-direct" not in harness.supervisor.children
    assert repository.generations == {"a-direct": 1, "b-meshcore": 1, "c-mqtt": 1}


@pytest.mark.parametrize("held", ["meshcore:" + KEY, ble_endpoint_lock_key(ADDRESS)])
def test_a_held_radio_lock_consumes_no_generation_and_leaks_no_other_lock(
    harness: Harness, tmp_path: Path, held: str
) -> None:
    harness.repository.configured = {"radio": meshcore()}
    descriptor = source_process_lock(tmp_path / "radio-locks", held)
    try:
        harness.reconcile()
        assert harness.supervisor.children == {} and harness.repository.generations == {}
        assert harness.repository.reports[0][1].code == "source_lock_unavailable"
        # The source lock is free again. Taking it would otherwise fail here.
        os.close(source_process_lock(tmp_path / "locks", "radio"))
    finally:
        os.close(descriptor)
    harness.reconcile(5.1)
    assert harness.repository.generations == {"radio": 1}


def test_admission_lapse_retires_meshcore_but_not_passive_sources(harness: Harness) -> None:
    harness.repository.configured = {"mqtt": MQTT, "radio": meshcore()}
    harness.reconcile()
    harness.supervisor._fence_direct()  # pyright: ignore[reportPrivateUsage]
    assert set(harness.supervisor.children) == {"mqtt"}
    assert set(harness.supervisor.stopping) == {"radio"}
    assert harness.supervisor.failures == {}


def test_repeated_verified_session_loss_is_reported_as_contention(harness: Harness) -> None:
    harness.repository.configured = {"radio": meshcore()}
    for _ in range(3):
        harness.reconcile(61)
        harness.spawn.pipes[-1].messages.append(("heartbeat", "connected"))
        harness.reconcile()
        harness.spawn.processes[-1].alive = False
        harness.reconcile()
    source_id, health = harness.repository.reports[-1]
    assert source_id == "radio" and health.state == "contended"
    assert health.code == "radio_connection_flapping" and health.transport == "ble"
    started = len(harness.spawn.processes)
    harness.reconcile(59)
    assert len(harness.spawn.processes) == started == 3


def context(
    database: Database,
    directory: Path,
    settings: MeshCoreSettings,
    *,
    admission: Callable[[], bool] = lambda: True,
    **host: Any,
) -> SourceCollectorContext:
    return SourceCollectorContext(
        config=Config(database.engine.url, "unused", fixture_mode=False, **host),
        database=database,
        source=runtime_source(settings),
        opener=HpkeSecretOpener(MappingPrivateKeys({})),
        spool=ObservationSpool(directory / "spool", epoch=EPOCH),
        admission_allowed=admission,
        fingerprinter=HmacObservationFingerprinter(b"m" * 32, "synthetic-meshcore"),
    )


def test_host_policy_is_required_and_a_source_cannot_reserve_its_own_radio(
    database: Database, tmp_path: Path
) -> None:
    providers = default_source_providers()
    serial = meshcore(source_type="repeater_status", transport="serial", endpoint=SERIAL)
    denials: tuple[tuple[MeshCoreSettings, dict[str, Any], str], ...] = (
        (meshcore(), {}, "bluetooth_not_enabled"),
        (meshcore(), {"bluetooth_reserved_addresses": (ADDRESS,)}, "bluetooth_not_enabled"),
        (serial, {"serial_devices": ("/dev/other-radio",)}, "serial_device_not_mapped"),
    )
    for settings, host, code in denials:
        with pytest.raises(SourceError) as denied:
            providers.create_collector(context(database, tmp_path, settings, **host))
        assert denied.value.code == code

    mapped = providers.create_collector(
        context(database, tmp_path, serial, serial_devices=(SERIAL,))
    )
    assert isinstance(mapped, MeshCoreCollector) and not mapped.bluetooth_reserved
    for reserved, expected in (
        ((), False),
        (("02:00:00:00:00:99",), False),
        (("*",), False),
        ((ADDRESS.lower(),), True),
    ):
        collector = providers.create_collector(
            context(
                database,
                tmp_path,
                meshcore(),
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=reserved,
            )
        )
        assert isinstance(collector, MeshCoreCollector)
        assert collector.bluetooth_reserved is expected


@pytest.mark.parametrize(
    ("reserved", "expected"), [((), [None]), ((ADDRESS,), [True, False, False])]
)
def test_recovery_authority_requires_a_reservation_and_follows_live_admission(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reserved: tuple[str, ...],
    expected: list[bool | None],
) -> None:
    gate, stop = AdmissionGate(), asyncio.Event()
    seen: list[bool | None] = []

    @asynccontextmanager
    async def open_link(
        _settings: MeshCoreSettings,
        *,
        ble_recovery_allowed: Callable[[], bool] | None = None,
        ble_open_failed: Callable[[LinkHealth], None] | None = None,
    ) -> AsyncGenerator[MeshCoreLink]:
        if ble_recovery_allowed is None:
            seen.append(None)
        else:
            seen.append(ble_recovery_allowed())
            gate.clear()
            seen.append(ble_recovery_allowed())
            gate.set()
            stop.set()
            seen.append(ble_recovery_allowed())
        raise TransportError("ble_device_in_use")
        yield

    monkeypatch.setattr(meshcore_source, "open_link", open_link)
    gate.set()
    collector = default_source_providers().create_collector(
        context(
            database,
            tmp_path,
            meshcore(),
            admission=gate.is_set,
            bluetooth_enabled=True,
            bluetooth_reserved_addresses=reserved,
        )
    )
    assert isinstance(collector, MeshCoreCollector)
    asyncio.run(collector.receive(stop))
    assert collector.health.code == "ble_device_in_use"
    assert seen == expected
