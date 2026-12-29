"""Trusted source provider registry, policy bounds, and child factory dispatch."""

import asyncio
import base64
import multiprocessing
import pickle
import signal
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import pytest
from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.plugins import (
    CONFIGURED_SOURCE_LIFECYCLE,
    CONTRACT_VERSION,
    PluginContractError,
    PluginManifest,
)
from bunnyui.domain.radio_runtime import RadioBinding
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceError
from bunnyui.ports.plugins import ConfiguredSourceCollector
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.mqtt_source import SourceCollector
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProvider,
    SourceProviderRegistry,
    default_source_providers,
)
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import Database
from bunnyui_meshcore import MANIFEST as BUILTIN_MESHCORE_MANIFEST
from bunnyui_meshtastic_direct import MANIFEST as DIRECT_MANIFEST
from bunnyui_meshtastic_mqtt import MANIFEST as MQTT_MANIFEST
from sqlalchemy.engine import URL


@dataclass(frozen=True)
class MeshCoreSettings:
    name: str
    network_id: str
    endpoint: str
    enabled: bool = False


MESHCORE_MANIFEST = PluginManifest(
    id="bunnyui.meshcore",
    version="1.0.0",
    contract_version=CONTRACT_VERSION,
    configuration_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["name", "network_id", "endpoint"],
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 120},
            "network_id": {"type": "string", "minLength": 1, "maxLength": 120},
            "endpoint": {"type": "string", "minLength": 1, "maxLength": 253},
            "enabled": {"type": "boolean", "default": False},
        },
    },
    capabilities=frozenset({"observe"}),
    required_permissions=frozenset({"observe:read"}),
    lifecycle=CONFIGURED_SOURCE_LIFECYCLE,
    kind="configured_source_provider",
    source_kind="meshcore",
)


class FakeCollector:
    def __init__(self, state: str = "connected") -> None:
        self.transport_state = state
        self.serves_apps = False
        self.ran = False

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None:
        del stop
        self.ran = True
        heartbeat()


def _mqtt_source() -> RuntimeSource:
    return RuntimeSource(
        id="source-mqtt-1",
        revision=1,
        generation=1,
        client_id="bunny-ui-source-mqtt-1",
        settings=MqttSettings(
            "Fictional MQTT",
            "network-1",
            "broker.invalid",
            ("fictional/2/e/#",),
            enabled=True,
        ),
        credentials=None,
        channels=(),
        epoch="epoch-1",
    )


def _direct_source(*, transport: str = "tcp", endpoint: str = "gateway.invalid") -> RuntimeSource:
    settings = DirectSettings(
        "Fictional Direct",
        "network-1",
        "ble" if transport == "ble" else "serial" if transport == "serial" else "tcp",
        endpoint,
        "!11223344",
        enabled=True,
    )
    return RuntimeSource(
        id="source-direct-1",
        revision=1,
        generation=1,
        client_id="bunny-ui-source-direct-1",
        settings=settings,
        credentials=None,
        channels=(),
        epoch="epoch-1",
    )


def _context(
    database: Database,
    source: RuntimeSource,
    spool_dir: Path,
    *,
    bluetooth_enabled: bool = False,
    bluetooth_reserved_addresses: tuple[str, ...] = (),
    serial_devices: tuple[str, ...] = (),
) -> SourceCollectorContext:
    config = Config(
        database.engine.url,
        "unused",
        fixture_mode=False,
        bluetooth_enabled=bluetooth_enabled,
        bluetooth_reserved_addresses=bluetooth_reserved_addresses,
        serial_devices=serial_devices,
    )
    return SourceCollectorContext(
        config=config,
        database=database,
        source=source,
        opener=HpkeSecretOpener(MappingPrivateKeys({})),
        spool=ObservationSpool(spool_dir, epoch=source.epoch),
        admission_allowed=lambda: True,
        fingerprinter=HmacObservationFingerprinter(b"p" * 32, "synthetic-test"),
    )


def test_default_providers_dispatch_mqtt_and_direct_collectors_and_host_policy(
    tmp_path: Path,
) -> None:
    providers = default_source_providers()
    assert providers.kinds() == ("mqtt", "direct", "meshcore")
    assert providers.manifests() == (MQTT_MANIFEST, DIRECT_MANIFEST, BUILTIN_MESHCORE_MANIFEST)

    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    try:
        mqtt_collector = providers.create_collector(
            _context(database, _mqtt_source(), tmp_path / "spool-mqtt")
        )
        assert isinstance(mqtt_collector, SourceCollector)

        tcp_collector = providers.create_collector(
            _context(database, _direct_source(), tmp_path / "spool-tcp")
        )
        assert isinstance(tcp_collector, DirectCollector)

        with pytest.raises(SourceError) as ble_denied:
            providers.create_collector(
                _context(
                    database,
                    _direct_source(transport="ble", endpoint="02:00:00:00:00:01"),
                    tmp_path / "spool-ble-denied",
                    bluetooth_enabled=False,
                )
            )
        assert ble_denied.value.code == "bluetooth_not_enabled"

        ble_collector = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="02:00:00:00:00:01"),
                tmp_path / "spool-ble",
                bluetooth_enabled=True,
            )
        )
        assert isinstance(ble_collector, DirectCollector)

        with pytest.raises(SourceError) as serial_denied:
            providers.create_collector(
                _context(
                    database,
                    _direct_source(transport="serial", endpoint="/dev/fixture-radio"),
                    tmp_path / "spool-serial-denied",
                    serial_devices=("/dev/other-radio",),
                )
            )
        assert serial_denied.value.code == "serial_device_not_mapped"

        serial_collector = providers.create_collector(
            _context(
                database,
                _direct_source(transport="serial", endpoint="/dev/fixture-radio"),
                tmp_path / "spool-serial",
                serial_devices=("/dev/fixture-radio",),
            )
        )
        assert isinstance(serial_collector, DirectCollector)
    finally:
        database.dispose()


def test_providers_declare_process_names_and_radio_bindings() -> None:
    providers = default_source_providers()
    assert [providers.get(kind).process_name for kind in providers.kinds()] == [
        "bunny-ui-mqtt-source",
        "bunny-ui-direct-source",
        "bunny-ui-meshcore-source",
    ]
    assert providers.radio_binding(_mqtt_source()) is None
    direct = _direct_source()
    binding = providers.radio_binding(direct)
    assert binding == RadioBinding("!11223344", "tcp", "gateway.invalid", 4403)

    # Replacing only the collector of a built-in radio kind cannot drop its fencing.
    replaced = SourceProviderRegistry(
        (
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=lambda _ctx: FakeCollector(),
            ),
        )
    )
    assert replaced.radio_binding(direct) == binding


def test_default_registry_survives_transfer_to_a_spawned_process() -> None:
    providers = default_source_providers()
    transferred = pickle.loads(pickle.dumps(providers))
    assert isinstance(transferred, SourceProviderRegistry)
    assert transferred.kinds() == providers.kinds()
    for kind in providers.kinds():
        assert transferred.get(kind) == providers.get(kind)
    for source in (_mqtt_source(), _direct_source()):
        assert transferred.radio_binding(source) == providers.radio_binding(source)


def test_validate_connection_capability_is_explicit_and_mqtt_specific() -> None:
    seen: list[str] = []

    async def fake_validate(
        source: RuntimeSource, _opener: SecretOpener, _stop: asyncio.Event
    ) -> str | None:
        seen.append(source.id)
        return None

    registry = SourceProviderRegistry(
        (
            SourceProvider(
                kind="mqtt",
                manifest=MQTT_MANIFEST,
                settings_type=MqttSettings,
                collector_factory=lambda _ctx: FakeCollector(),
                validate_connection=fake_validate,
            ),
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=lambda _ctx: FakeCollector(),
                validate_connection=None,
            ),
        )
    )
    opener = HpkeSecretOpener(MappingPrivateKeys({}))

    async def check() -> None:
        assert await registry.validate_connection(_mqtt_source(), opener, asyncio.Event()) is None
        assert seen == ["source-mqtt-1"]
        with pytest.raises(SourceError) as direct_denied:
            await registry.validate_connection(_direct_source(), opener, asyncio.Event())
        assert direct_denied.value.code == "source_check_unsupported"

    asyncio.run(check())


def test_registry_enforces_unique_kinds_settings_and_capability_consistency() -> None:
    async def noop_validator(
        _source: RuntimeSource, _opener: SecretOpener, _stop: asyncio.Event
    ) -> str | None:
        return None

    with pytest.raises(PluginContractError, match="source_kind"):
        SourceProviderRegistry(
            (
                SourceProvider(
                    kind="other",
                    manifest=MQTT_MANIFEST,
                    settings_type=MqttSettings,
                    collector_factory=lambda _ctx: FakeCollector(),
                    validate_connection=noop_validator,
                ),
            )
        )

    with pytest.raises(PluginContractError, match="validate_connection"):
        SourceProviderRegistry(
            (
                SourceProvider(
                    kind="mqtt",
                    manifest=MQTT_MANIFEST,
                    settings_type=MqttSettings,
                    collector_factory=lambda _ctx: FakeCollector(),
                    validate_connection=None,
                ),
            )
        )

    with pytest.raises(PluginContractError, match="validate_connection"):
        SourceProviderRegistry(
            (
                SourceProvider(
                    kind="direct",
                    manifest=DIRECT_MANIFEST,
                    settings_type=DirectSettings,
                    collector_factory=lambda _ctx: FakeCollector(),
                    validate_connection=noop_validator,
                ),
            )
        )

    registry = SourceProviderRegistry(
        (
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=lambda _ctx: FakeCollector(),
            ),
        )
    )
    with pytest.raises(PluginContractError, match="duplicate configured source kind"):
        registry.register(
            SourceProvider(
                kind="direct",
                manifest=replace(DIRECT_MANIFEST, id="bunnyui.direct_clone"),
                settings_type=MeshCoreSettings,
                collector_factory=lambda _ctx: FakeCollector(),
            )
        )
    with pytest.raises(PluginContractError, match="duplicate source settings"):
        registry.register(
            SourceProvider(
                kind="meshcore",
                manifest=MESHCORE_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=lambda _ctx: FakeCollector(),
            )
        )
    with pytest.raises(SourceError) as unknown:
        registry.provider_for(_mqtt_source())
    assert unknown.value.code == "unknown_source_kind"

    @dataclass(frozen=True)
    class MismatchedSource:
        kind: str
        settings: MqttSettings

    mismatched = cast(
        RuntimeSource, MismatchedSource("direct", cast(MqttSettings, _mqtt_source().settings))
    )
    with pytest.raises(SourceError) as mismatch:
        registry.provider_for(mismatched)
    assert mismatch.value.code == "source_kind_mismatch"


def test_child_dispatches_registered_future_meshcore_provider_without_supervisor_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[FakeCollector] = []
    locked: list[tuple[Path, str]] = []

    def meshcore_factory(context: SourceCollectorContext) -> ConfiguredSourceCollector:
        settings: object = context.source.settings
        assert isinstance(settings, MeshCoreSettings)
        collector = FakeCollector("connected")
        created.append(collector)
        return collector

    async def mqtt_check(
        _source: RuntimeSource, _opener: SecretOpener, _stop: asyncio.Event
    ) -> str | None:
        return None

    registry = SourceProviderRegistry(
        (
            SourceProvider(
                kind="mqtt",
                manifest=MQTT_MANIFEST,
                settings_type=MqttSettings,
                collector_factory=lambda _ctx: FakeCollector("subscribed"),
                validate_connection=mqtt_check,
            ),
            SourceProvider(
                kind="meshcore",
                manifest=MESHCORE_MANIFEST,
                settings_type=MeshCoreSettings,
                collector_factory=meshcore_factory,
            ),
        )
    )
    meshcore_source = RuntimeSource(
        id="source-meshcore-1",
        revision=1,
        generation=1,
        client_id="bunny-ui-meshcore-1",
        settings=cast(
            MqttSettings,
            MeshCoreSettings("Fictional MeshCore", "network-mc", "/dev/fictional-mc", True),
        ),
        credentials=None,
        channels=(),
        epoch="epoch-1",
    )
    active_source: list[RuntimeSource] = [meshcore_source]

    class FakeDatabase:
        def __init__(self, _url: URL, *, schema: str = "public") -> None:
            self.schema = schema
            self.disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class FakeRepository:
        def __init__(self, _database: object) -> None:
            pass

        def load(
            self, _source_id: str, _revision: int, _generation: int | None = None
        ) -> RuntimeSource:
            return active_source[0]

    def fake_lock(directory: Path, source_id: str) -> int:
        locked.append((directory, source_id))
        return 0

    monkeypatch.setattr(source_supervisor, "Database", FakeDatabase)
    monkeypatch.setattr(source_supervisor, "SourceRuntimeRepository", FakeRepository)
    monkeypatch.setattr(source_supervisor, "source_process_lock", fake_lock)

    url = URL.create("postgresql+psycopg", host="127.0.0.1")
    observation_key = tmp_path / "synthetic-observation-key"
    observation_key.write_text(base64.b64encode(b"p" * 32).decode("ascii"))
    observation_key.chmod(0o600)
    config = Config(
        url,
        "unused",
        fixture_mode=False,
        runtime_dir=tmp_path,
        observation_fingerprint_key_file=observation_key,
    )
    gate = source_supervisor.AdmissionGate()
    gate.set()

    def run_child_in_process(source: RuntimeSource, generation: int | None) -> list[object]:
        active_source[0] = source
        read, write = multiprocessing.get_context("spawn").Pipe(duplex=False)
        signals = (signal.SIGTERM, signal.SIGINT)
        previous = {signum: signal.getsignal(signum) for signum in signals}
        try:
            source_supervisor._child(  # pyright: ignore[reportPrivateUsage]
                config,
                url,
                "public",
                source.id,
                source.revision,
                generation,
                write,
                gate,
                providers=registry,
            )
            messages: list[object] = []
            while read.poll(0.1):
                try:
                    messages.append(read.recv())
                except EOFError:
                    break
            return messages
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            read.close()
            write.close()

    messages = run_child_in_process(meshcore_source, 1)
    assert len(created) == 1 and created[0].ran is True
    assert messages == [("heartbeat", "connected")]
    assert locked == [(tmp_path / "locks", "source-meshcore-1")]

    assert run_child_in_process(_mqtt_source(), None) == [("check", None)]
    assert run_child_in_process(meshcore_source, None) == [("failed", "source_failed")]


@pytest.mark.parametrize("fixture_mode", [True, False])
def test_composition_registers_configured_source_providers_with_plugin_loader(
    fixture_mode: bool,
) -> None:
    url = URL.create("postgresql+psycopg", host="127.0.0.1")
    database = Database(url)
    try:
        services = compose(Config(url, "unused", fixture_mode=fixture_mode), database)
        assert services.source_providers.kinds() == ("mqtt", "direct", "meshcore")
        manifest_ids = [item.id for item in services.plugins.manifests()]
        expected = ["bunnyui.meshtastic_mqtt", "bunnyui.meshtastic_direct", "bunnyui.meshcore"]
        if fixture_mode:
            expected.append("bunnyui.fixture")
        assert manifest_ids == expected
        assert services.plugins.providers() == (
            MQTT_MANIFEST,
            DIRECT_MANIFEST,
            BUILTIN_MESHCORE_MANIFEST,
        )
        assert all(
            item.required_permissions <= ALL_PERMISSIONS for item in services.plugins.manifests()
        )
    finally:
        database.dispose()


def test_direct_provider_forwards_bluetooth_reservation_only_for_allowed_ble_endpoints(
    tmp_path: Path,
) -> None:
    providers = default_source_providers()
    database = Database(URL.create("postgresql+psycopg", host="127.0.0.1"))
    try:
        unreserved = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="aa:bb:cc:dd:ee:01"),
                tmp_path / "spool-unreserved",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=(),
            )
        )
        assert isinstance(unreserved, DirectCollector)
        assert unreserved.bluetooth_reserved is False

        other_reserved = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="aa:bb:cc:dd:ee:02"),
                tmp_path / "spool-other-reserved",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("AA:BB:CC:DD:EE:01",),
            )
        )
        assert isinstance(other_reserved, DirectCollector)
        assert other_reserved.bluetooth_reserved is False

        wildcard_ignored = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="aa:bb:cc:dd:ee:01"),
                tmp_path / "spool-wildcard",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("*",),
            )
        )
        assert isinstance(wildcard_ignored, DirectCollector)
        assert wildcard_ignored.bluetooth_reserved is False

        reserved_lower_endpoint = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="aa:bb:cc:dd:ee:01"),
                tmp_path / "spool-reserved-lower",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("AA:BB:CC:DD:EE:01",),
            )
        )
        assert isinstance(reserved_lower_endpoint, DirectCollector)
        assert reserved_lower_endpoint.bluetooth_reserved is True

        reserved_upper_endpoint = providers.create_collector(
            _context(
                database,
                _direct_source(transport="ble", endpoint="AA:BB:CC:DD:EE:01"),
                tmp_path / "spool-reserved-upper",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("aa:bb:cc:dd:ee:01",),
            )
        )
        assert isinstance(reserved_upper_endpoint, DirectCollector)
        assert reserved_upper_endpoint.bluetooth_reserved is True

        with pytest.raises(SourceError) as ble_denied:
            providers.create_collector(
                _context(
                    database,
                    _direct_source(transport="ble", endpoint="aa:bb:cc:dd:ee:01"),
                    tmp_path / "spool-disabled-reserved",
                    bluetooth_enabled=False,
                    bluetooth_reserved_addresses=("AA:BB:CC:DD:EE:01",),
                )
            )
        assert ble_denied.value.code == "bluetooth_not_enabled"

        tcp_collector = providers.create_collector(
            _context(
                database,
                _direct_source(transport="tcp", endpoint="gateway.invalid"),
                tmp_path / "spool-tcp-reserved",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("AA:BB:CC:DD:EE:01",),
            )
        )
        assert isinstance(tcp_collector, DirectCollector)
        assert tcp_collector.bluetooth_reserved is False

        serial_collector = providers.create_collector(
            _context(
                database,
                _direct_source(transport="serial", endpoint="/dev/fixture-radio"),
                tmp_path / "spool-serial-reserved",
                bluetooth_enabled=True,
                bluetooth_reserved_addresses=("AA:BB:CC:DD:EE:01",),
                serial_devices=("/dev/fixture-radio",),
            )
        )
        assert isinstance(serial_collector, DirectCollector)
        assert serial_collector.bluetooth_reserved is False
    finally:
        database.dispose()
