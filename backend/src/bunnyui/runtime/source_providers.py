"""Trusted registry mapping configured source kinds to collector factories."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.plugins import PluginContractError, PluginManifest
from bunnyui.domain.radio_runtime import RadioBinding
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceError
from bunnyui.ports.plugins import ConfiguredSourceCollector, SourceConnectionValidator
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.config import Config
from bunnyui.runtime.device_access import serial_path
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.mqtt_source import SourceCollector
from bunnyui.runtime.mqtt_source import validate_connection as validate_mqtt_connection
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.services.plugins import validate_provider_manifest
from bunnyui.storage.database import Database
from bunnyui_meshcore import MANIFEST as MESHCORE_MANIFEST
from bunnyui_meshtastic_direct import MANIFEST as DIRECT_MANIFEST
from bunnyui_meshtastic_mqtt import MANIFEST as MQTT_MANIFEST


@dataclass(frozen=True)
class SourceCollectorContext:
    """Runtime dependencies passed to a configured source collector factory."""

    config: Config
    database: Database
    source: RuntimeSource
    opener: SecretOpener
    spool: ObservationSpool
    admission_allowed: Callable[[], bool]
    fingerprinter: HmacObservationFingerprinter


ConfiguredCollectorFactory = Callable[[SourceCollectorContext], ConfiguredSourceCollector]
RadioBindingFactory = Callable[[RuntimeSource], RadioBinding]


@dataclass(frozen=True)
class SourceProvider:
    """Trusted configured-source registration pairing metadata with runtime factories.

    Source processes are spawned with their registry, so every callback of a launched
    provider must be a module-level function.
    """

    kind: str
    manifest: PluginManifest
    settings_type: type[object]
    collector_factory: ConfiguredCollectorFactory
    validate_connection: SourceConnectionValidator | None = None
    # Declares that each source owns a physical radio. Passive providers omit it.
    radio_binding: RadioBindingFactory | None = None

    @property
    def process_name(self) -> str:
        return f"bunny-ui-{self.kind}-source"


def configured_radio_binding(source: RuntimeSource) -> RadioBinding:
    """Bind a built-in radio source to its expected identity and configured endpoint."""
    settings = source.settings
    if not isinstance(settings, DirectSettings | MeshCoreSettings):
        raise SourceError("source_kind_mismatch")
    return RadioBinding(
        settings.expected_node_id, settings.transport, settings.endpoint, settings.port
    )


# These settings always describe a physical radio. A registration that only replaces
# their collector cannot drop the fencing by omitting a binding.
_BUILTIN_RADIO_SETTINGS: frozenset[type[object]] = frozenset({DirectSettings, MeshCoreSettings})


class SourceProviderRegistry:
    """Explicit trusted registry mapping configured source kinds to factories."""

    def __init__(
        self,
        providers: Sequence[SourceProvider] = (),
        *,
        granted_permissions: frozenset[str] = ALL_PERMISSIONS,
    ) -> None:
        self._providers: dict[str, SourceProvider] = {}
        self._by_settings_type: dict[type[object], str] = {}
        self._plugin_ids: set[str] = set()
        for provider in providers:
            self.register(provider, granted_permissions)

    def register(
        self,
        provider: SourceProvider,
        granted_permissions: frozenset[str] = ALL_PERMISSIONS,
    ) -> None:
        validate_provider_manifest(provider.manifest, granted_permissions)
        if provider.manifest.source_kind != provider.kind:
            raise PluginContractError("source provider kind must match manifest source_kind")
        if provider.kind in self._providers:
            raise PluginContractError("duplicate configured source kind")
        if provider.manifest.id in self._plugin_ids:
            raise PluginContractError("duplicate plugin registration")
        if provider.settings_type in self._by_settings_type:
            raise PluginContractError("duplicate source settings registration")
        declares_check = "validate_connection" in provider.manifest.capabilities
        if declares_check != (provider.validate_connection is not None):
            raise PluginContractError(
                "validate_connection capability must match registered connection validator"
            )
        if (
            "diagnostics" in provider.manifest.capabilities
            and provider.radio_binding is None
            and provider.settings_type not in _BUILTIN_RADIO_SETTINGS
        ):
            raise PluginContractError("diagnostic providers must declare physical radio ownership")
        self._providers[provider.kind] = provider
        self._by_settings_type[provider.settings_type] = provider.kind
        self._plugin_ids.add(provider.manifest.id)

    def get(self, kind: str) -> SourceProvider:
        provider = self._providers.get(kind)
        if provider is None:
            raise SourceError("unknown_source_kind")
        return provider

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._providers)

    def manifests(self) -> tuple[PluginManifest, ...]:
        return tuple(provider.manifest for provider in self._providers.values())

    def resolve_kind(self, source: RuntimeSource) -> str:
        explicit: object = getattr(source, "kind", None)
        if isinstance(explicit, str):
            if explicit not in self._providers:
                raise SourceError("unknown_source_kind")
            return explicit
        kind = self._by_settings_type.get(type(source.settings))
        if kind is None:
            raise SourceError("unknown_source_kind")
        return kind

    def provider_for(self, source: RuntimeSource) -> SourceProvider:
        provider = self.get(self.resolve_kind(source))
        if not isinstance(source.settings, provider.settings_type):
            raise SourceError("source_kind_mismatch")
        return provider

    def radio_binding(self, source: RuntimeSource) -> RadioBinding | None:
        """Return the radio that this source owns, or None for a passive source."""
        provider = self.provider_for(source)
        if provider.radio_binding is not None:
            return provider.radio_binding(source)
        if provider.settings_type in _BUILTIN_RADIO_SETTINGS:
            return configured_radio_binding(source)
        return None

    def create_collector(self, context: SourceCollectorContext) -> ConfiguredSourceCollector:
        return self.provider_for(context.source).collector_factory(context)

    async def validate_connection(
        self, source: RuntimeSource, opener: SecretOpener, stop: asyncio.Event
    ) -> str | None:
        provider = self.provider_for(source)
        if (
            "validate_connection" not in provider.manifest.capabilities
            or provider.validate_connection is None
        ):
            raise SourceError("source_check_unsupported")
        return await provider.validate_connection(source, opener, stop)


def create_mqtt_collector(context: SourceCollectorContext) -> ConfiguredSourceCollector:
    """Build the configured Meshtastic MQTT collector from runtime dependencies."""
    if not isinstance(context.source.settings, MqttSettings):
        raise SourceError("source_kind_mismatch")
    return SourceCollector(
        context.database,
        context.source,
        context.opener,
        context.spool,
        context.admission_allowed,
        fingerprinter=context.fingerprinter,
    )


def _under_host_policy(context: SourceCollectorContext) -> tuple[RuntimeSource, bool]:
    """Require the host's opt-in, and return the source with the path of its port here.

    The flag says whether the host reserves this Bluetooth radio. Only host configuration
    grants either permission. A saved source cannot.
    """
    config, settings = context.config, context.source.settings
    if not isinstance(settings, DirectSettings | MeshCoreSettings):
        raise SourceError("source_kind_mismatch")
    if settings.transport == "serial":
        path = serial_path(config, settings.endpoint)
        return replace(context.source, settings=replace(settings, endpoint=path)), False
    if settings.transport == "ble" and not config.bluetooth_enabled:
        raise SourceError("bluetooth_not_enabled")
    return context.source, settings.transport == "ble" and any(
        address.upper() == settings.endpoint.upper()
        for address in config.bluetooth_reserved_addresses
    )


def create_direct_collector(context: SourceCollectorContext) -> ConfiguredSourceCollector:
    """Build the configured direct Meshtastic collector after host policy checks."""
    if not isinstance(context.source.settings, DirectSettings):
        raise SourceError("source_kind_mismatch")
    source, reserved = _under_host_policy(context)
    return DirectCollector(
        context.database,
        source,
        context.spool,
        context.admission_allowed,
        fingerprinter=context.fingerprinter,
        bluetooth_reserved=reserved,
        runtime_dir=context.config.runtime_dir,
        tested_radios=context.config.tested_radios,
        saved_endpoint=context.source.settings.endpoint,
    )


def create_meshcore_collector(context: SourceCollectorContext) -> ConfiguredSourceCollector:
    """Build the configured MeshCore collector under the same host policy checks."""
    if not isinstance(context.source.settings, MeshCoreSettings):
        raise SourceError("source_kind_mismatch")
    source, reserved = _under_host_policy(context)
    return MeshCoreCollector(
        context.database,
        source,
        context.spool,
        context.admission_allowed,
        fingerprinter=context.fingerprinter,
        bluetooth_reserved=reserved,
        tested_radios=context.config.tested_radios,
        saved_endpoint=context.source.settings.endpoint,
    )


def default_source_providers() -> SourceProviderRegistry:
    """Wire the trusted first-party configured source providers."""
    return SourceProviderRegistry(
        (
            SourceProvider(
                kind="mqtt",
                manifest=MQTT_MANIFEST,
                settings_type=MqttSettings,
                collector_factory=create_mqtt_collector,
                validate_connection=validate_mqtt_connection,
            ),
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=create_direct_collector,
                validate_connection=None,
                radio_binding=configured_radio_binding,
            ),
            SourceProvider(
                kind="meshcore",
                manifest=MESHCORE_MANIFEST,
                settings_type=MeshCoreSettings,
                collector_factory=create_meshcore_collector,
                validate_connection=None,
                radio_binding=configured_radio_binding,
            ),
        )
    )
