"""Plugin loader, provider manifest, and public configuration schema contracts."""

import ast
import json
from dataclasses import MISSING, fields, replace
from pathlib import Path
from typing import cast

import pytest
from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MAX_MESHCORE_NETWORK_ID_LENGTH, MeshCoreSettings
from bunnyui.domain.observations import WorkReceipt
from bunnyui.domain.plugins import (
    CONFIGURED_SOURCE_LIFECYCLE,
    CONTRACT_VERSION,
    FIXTURE_ADAPTER_LIFECYCLE,
    PluginContractError,
    PluginManifest,
)
from bunnyui.domain.sources import MqttSettings
from bunnyui.ports.observations import ObservationWorkPort
from bunnyui.services.plugins import (
    EMPTY_CONFIGURATION_SCHEMA,
    PluginLoader,
    validate_provider_configuration_schema,
)
from bunnyui_fixture import MANIFEST as FIXTURE_MANIFEST
from bunnyui_fixture import FixtureAdapter
from bunnyui_meshcore import CONFIGURATION_SCHEMA as MESHCORE_SCHEMA
from bunnyui_meshcore import MANIFEST as MESHCORE_MANIFEST
from bunnyui_meshtastic_direct import CONFIGURATION_SCHEMA as DIRECT_SCHEMA
from bunnyui_meshtastic_direct import MANIFEST as DIRECT_MANIFEST
from bunnyui_meshtastic_mqtt import CONFIGURATION_SCHEMA as MQTT_SCHEMA
from bunnyui_meshtastic_mqtt import MANIFEST as MQTT_MANIFEST

SECRET_FIELD_NAMES = frozenset(
    {
        "credentials",
        "username",
        "password",
        "channels",
        "channel_keys",
        "key",
        "psk",
        "secret",
        "revision",
    }
)


class CustomAdapter:
    def __init__(self, manifest: PluginManifest) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    def start(self, sink: ObservationWorkPort) -> None:
        _ = sink

    def collect(self) -> WorkReceipt:
        return WorkReceipt("work-1", False)

    def stop(self) -> None:
        return


def _properties(schema: dict[str, object]) -> dict[str, object]:
    raw = schema["properties"]
    assert isinstance(raw, dict)
    return cast(dict[str, object], raw)


def test_fixture_adapter_contract_remains_strict_and_truthful() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    (adapter,) = loader.load(["bunnyui.fixture"], frozenset({"observe:read"}))
    assert adapter.manifest == FIXTURE_MANIFEST
    assert adapter.manifest.kind == "fixture_adapter"
    assert adapter.manifest.source_kind is None
    assert adapter.manifest.contract_version == CONTRACT_VERSION
    assert adapter.manifest.lifecycle == FIXTURE_ADAPTER_LIFECYCLE
    assert adapter.manifest.capabilities == frozenset({"observe"})
    assert adapter.manifest.configuration_schema == EMPTY_CONFIGURATION_SCHEMA
    assert loader.manifests() == (FIXTURE_MANIFEST,)


@pytest.mark.parametrize(
    "bad_manifest",
    [
        replace(FIXTURE_MANIFEST, id="bunnyui.other"),
        replace(FIXTURE_MANIFEST, contract_version=2),
        replace(FIXTURE_MANIFEST, version="1.0"),
        replace(FIXTURE_MANIFEST, kind="configured_source_provider"),
        replace(FIXTURE_MANIFEST, source_kind="fixture"),
        replace(FIXTURE_MANIFEST, capabilities=frozenset({"observe", "validate_connection"})),
        replace(FIXTURE_MANIFEST, capabilities=frozenset({"unknown"})),
        replace(FIXTURE_MANIFEST, required_permissions=frozenset({"unknown:perm"})),
        replace(FIXTURE_MANIFEST, required_permissions=frozenset({"admin"})),
        replace(FIXTURE_MANIFEST, lifecycle=CONFIGURED_SOURCE_LIFECYCLE),
        replace(FIXTURE_MANIFEST, configuration_schema=MQTT_SCHEMA),
    ],
)
def test_fixture_loader_rejects_incompatible_manifests(bad_manifest: PluginManifest) -> None:
    loader = PluginLoader({"bunnyui.fixture": lambda: CustomAdapter(bad_manifest)})
    with pytest.raises(PluginContractError):
        loader.load(["bunnyui.fixture"], frozenset({"observe:read"}))


def test_fixture_loader_rejects_unregistered_and_duplicate_ids() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    with pytest.raises(PluginContractError, match="trusted registry"):
        loader.load(["bunnyui.untrusted"], ALL_PERMISSIONS)
    with pytest.raises(PluginContractError, match="duplicate"):
        loader.load(["bunnyui.fixture", "bunnyui.fixture"], ALL_PERMISSIONS)


def test_meshtastic_provider_manifests_publish_public_settings_and_lifecycles() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    loader.register_provider(MQTT_MANIFEST, frozenset({"observe:read"}))
    loader.register_provider(DIRECT_MANIFEST, frozenset({"observe:read", "radio:command"}))

    assert MQTT_MANIFEST.kind == "configured_source_provider"
    assert MQTT_MANIFEST.source_kind == "mqtt"
    assert MQTT_MANIFEST.lifecycle == CONFIGURED_SOURCE_LIFECYCLE
    assert MQTT_MANIFEST.capabilities == frozenset({"observe", "validate_connection"})
    assert MQTT_MANIFEST.configuration_schema == MQTT_SCHEMA

    assert DIRECT_MANIFEST.kind == "configured_source_provider"
    assert DIRECT_MANIFEST.source_kind == "direct"
    assert DIRECT_MANIFEST.lifecycle == CONFIGURED_SOURCE_LIFECYCLE
    assert DIRECT_MANIFEST.capabilities == frozenset({"observe", "diagnostics"})
    assert "validate_connection" not in DIRECT_MANIFEST.capabilities
    assert DIRECT_MANIFEST.configuration_schema == DIRECT_SCHEMA

    mqtt_properties = _properties(MQTT_MANIFEST.configuration_schema)
    assert set(mqtt_properties) == {item.name for item in fields(MqttSettings)}
    assert set(mqtt_properties).isdisjoint(SECRET_FIELD_NAMES)
    assert MQTT_MANIFEST.configuration_schema["additionalProperties"] is False
    assert MQTT_MANIFEST.configuration_schema["required"] == [
        "name",
        "network_id",
        "hostname",
        "topics",
    ]

    direct_properties = _properties(DIRECT_MANIFEST.configuration_schema)
    assert set(direct_properties) == {item.name for item in fields(DirectSettings)}
    assert set(direct_properties).isdisjoint(SECRET_FIELD_NAMES)
    assert DIRECT_MANIFEST.configuration_schema["additionalProperties"] is False
    assert DIRECT_MANIFEST.configuration_schema["required"] == [
        "name",
        "network_id",
        "transport",
        "endpoint",
        "expected_node_id",
    ]

    json.dumps(MQTT_MANIFEST.configuration_schema, allow_nan=False)
    json.dumps(DIRECT_MANIFEST.configuration_schema, allow_nan=False)
    assert loader.providers() == (MQTT_MANIFEST, DIRECT_MANIFEST)


def test_meshcore_provider_manifest_matches_its_public_settings() -> None:
    loader = PluginLoader({})
    for manifest in (MQTT_MANIFEST, DIRECT_MANIFEST, MESHCORE_MANIFEST):
        loader.register_provider(manifest, frozenset({"observe:read", "radio:command"}))
    assert loader.providers()[-1] == MESHCORE_MANIFEST

    assert MESHCORE_MANIFEST.kind == "configured_source_provider"
    assert MESHCORE_MANIFEST.source_kind == "meshcore"
    assert MESHCORE_MANIFEST.lifecycle == CONFIGURED_SOURCE_LIFECYCLE
    # A connection check would open the radio's only client session.
    assert MESHCORE_MANIFEST.capabilities == frozenset({"observe"})
    assert MESHCORE_MANIFEST.required_permissions == frozenset({"observe:read"})

    schema = MESHCORE_MANIFEST.configuration_schema
    assert schema == MESHCORE_SCHEMA and schema["additionalProperties"] is False
    json.dumps(schema, allow_nan=False)
    properties = _properties(schema)
    settings = fields(MeshCoreSettings)
    assert set(properties) == {item.name for item in settings}
    assert set(properties).isdisjoint(SECRET_FIELD_NAMES | {"capabilities", "expected_node_id"})
    assert schema["required"] == [item.name for item in settings if item.default is MISSING]
    for item in settings:
        published = cast(dict[str, object], properties[item.name])
        if item.default is MISSING:
            assert "default" not in published
        else:
            assert published["default"] == item.default
    network = cast(dict[str, object], properties["network_id"])
    assert network["maxLength"] == MAX_MESHCORE_NETWORK_ID_LENGTH


@pytest.mark.parametrize(
    "bad_manifest",
    [
        replace(MQTT_MANIFEST, contract_version=2),
        replace(MQTT_MANIFEST, version="v1"),
        replace(MQTT_MANIFEST, kind="fixture_adapter"),
        replace(MQTT_MANIFEST, source_kind=None),
        replace(MQTT_MANIFEST, source_kind="Bad-Kind"),
        replace(MQTT_MANIFEST, lifecycle=FIXTURE_ADAPTER_LIFECYCLE),
        replace(MQTT_MANIFEST, lifecycle=("run", "stop")),
        replace(MQTT_MANIFEST, capabilities=frozenset({"validate_connection"})),
        replace(MQTT_MANIFEST, capabilities=frozenset({"observe", "transmit"})),
        replace(MQTT_MANIFEST, required_permissions=frozenset({"admin"})),
        replace(MQTT_MANIFEST, configuration_schema=EMPTY_CONFIGURATION_SCHEMA),
    ],
)
def test_provider_registration_rejects_invalid_manifests(bad_manifest: PluginManifest) -> None:
    loader = PluginLoader({})
    with pytest.raises(PluginContractError):
        loader.register_provider(bad_manifest, frozenset({"observe:read"}))


def test_diagnostics_require_a_declared_and_granted_radio_permission() -> None:
    loader = PluginLoader({})
    with pytest.raises(PluginContractError, match="permissions were not granted"):
        loader.register_provider(DIRECT_MANIFEST, frozenset({"observe:read"}))
    undeclared = replace(DIRECT_MANIFEST, required_permissions=frozenset({"observe:read"}))
    with pytest.raises(PluginContractError, match="diagnostic providers"):
        loader.register_provider(undeclared, frozenset({"observe:read", "radio:command"}))


def test_provider_registration_rejects_duplicate_ids_and_source_kinds() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    loader.load(["bunnyui.fixture"], ALL_PERMISSIONS)
    loader.register_provider(MQTT_MANIFEST, ALL_PERMISSIONS)

    with pytest.raises(PluginContractError, match="duplicate plugin"):
        loader.register_provider(MQTT_MANIFEST, ALL_PERMISSIONS)
    with pytest.raises(PluginContractError, match="duplicate plugin"):
        loader.register_provider(replace(MQTT_MANIFEST, id="bunnyui.fixture"), ALL_PERMISSIONS)
    with pytest.raises(PluginContractError, match="duplicate configured source kind"):
        loader.register_provider(replace(MQTT_MANIFEST, id="bunnyui.mqtt_clone"), ALL_PERMISSIONS)


@pytest.mark.parametrize(
    "bad_schema",
    [
        {},
        {"type": "array", "items": {"type": "string"}},
        {"type": "object", "properties": {}, "additionalProperties": False},
        {"type": "object", "properties": {"name": {"type": "string"}}},
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "additionalProperties": True,
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "additionalProperties": False,
            "$ref": "#/defs/secret",
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string", "writeOnly": True}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["missing"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name", "name"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string", "pattern": "["}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string", "minLength": 10, "maxLength": 2}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"port": {"type": "integer", "minimum": 10, "maximum": 5}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"port": {"type": "integer", "default": True}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"port": {"type": "integer", "minimum": False}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"timeout": {"type": "number", "default": float("nan")}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "transport": {"type": "string", "enum": ["tcp", "ble"], "default": "lora"}
            },
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"baudrate": {"type": "integer", "enum": [1, True]}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"topics": {"type": "array", "minItems": 1}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "a": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "b": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "c": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "d": {
                                            "type": "object",
                                            "additionalProperties": False,
                                            "properties": {"leaf": {"type": "string"}},
                                        }
                                    },
                                }
                            },
                        }
                    },
                }
            },
            "additionalProperties": False,
        },
    ],
)
def test_provider_schema_validator_rejects_malformed_or_unsupported_schemas(
    bad_schema: object,
) -> None:
    with pytest.raises(PluginContractError):
        validate_provider_configuration_schema(bad_schema)


def test_configured_provider_plugins_do_not_import_api_storage_runtime_or_frameworks() -> None:
    root = Path(__file__).resolve().parents[3]
    forbidden_prefixes = (
        "bunnyui.api",
        "bunnyui.storage",
        "bunnyui.runtime",
        "bunnyui.services",
        "fastapi",
        "pydantic",
        "sqlalchemy",
    )
    for relative in (
        "plugins/meshtastic_mqtt/bunnyui_meshtastic_mqtt/__init__.py",
        "plugins/meshtastic_direct/bunnyui_meshtastic_direct/__init__.py",
        "plugins/meshcore/bunnyui_meshcore/__init__.py",
    ):
        tree = ast.parse((root / relative).read_text())
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        for name in imported:
            assert not name.startswith(forbidden_prefixes), (relative, name)
