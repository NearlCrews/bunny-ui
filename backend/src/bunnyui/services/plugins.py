"""Validate explicit trusted adapter factories and configured source providers."""

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import cast

from bunnyui.domain.plugins import (
    CONFIGURED_SOURCE_LIFECYCLE,
    CONTRACT_VERSION,
    FIXTURE_ADAPTER_LIFECYCLE,
    PluginContractError,
    PluginManifest,
)
from bunnyui.ports.plugins import ObservationAdapter

AdapterFactory = Callable[[], ObservationAdapter]
EMPTY_CONFIGURATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
FIXTURE_CAPABILITIES = frozenset({"observe"})
PROVIDER_CAPABILITIES = frozenset({"observe", "validate_connection", "diagnostics"})
KNOWN_CAPABILITIES = FIXTURE_CAPABILITIES | PROVIDER_CAPABILITIES
KNOWN_PERMISSIONS = frozenset(
    {
        "observe:read",
        "messages:read",
        "messages:send",
        "radio:command",
        "rules:manage",
        "analysis:use",
        "analysis:cloud",
        "admin",
    }
)

_MAX_SCHEMA_DEPTH = 4
_PLUGIN_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}")
_SOURCE_KIND = re.compile(r"[a-z][a-z0-9_]{0,63}")
_PROPERTY_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,119}")
_SEMVER = re.compile(r"\d+\.\d+\.\d+")
_OBJECT_KEYS = frozenset(
    {"type", "properties", "required", "additionalProperties", "title", "description"}
)
_BASE_PROPERTY_KEYS = frozenset({"type", "title", "description", "default", "enum"})
_TYPE_KEYS: dict[str, frozenset[str]] = {
    "string": _BASE_PROPERTY_KEYS | {"minLength", "maxLength", "pattern"},
    "integer": _BASE_PROPERTY_KEYS | {"minimum", "maximum"},
    "number": _BASE_PROPERTY_KEYS | {"minimum", "maximum"},
    "boolean": _BASE_PROPERTY_KEYS,
    "array": _BASE_PROPERTY_KEYS | {"items", "minItems", "maxItems", "uniqueItems"},
    "object": _OBJECT_KEYS,
}


def _as_str_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    entries = cast(dict[object, object], value)
    if not all(isinstance(key, str) for key in entries):
        return None
    return cast(dict[str, object], entries)


def _as_list(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    return cast(list[object], value)


def _as_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return float(value)
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _validate_int(value: object, message: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PluginContractError(message)
    return value


def _validate_nonnegative_int(value: object, message: str) -> int:
    number = _validate_int(value, message)
    if number < 0:
        raise PluginContractError(message)
    return number


def _validate_nonempty_str(value: object, message: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PluginContractError(message)
    return value


def _matches_scalar_type(value: object, json_type: str) -> bool:
    if json_type == "string":
        return isinstance(value, str)
    if json_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "number":
        return _as_number(value) is not None
    if json_type == "boolean":
        return isinstance(value, bool)
    return False


def _enum_contains(items: list[object], target: object, json_type: str) -> bool:
    if json_type == "boolean":
        return any(isinstance(item, bool) and item is target for item in items)
    if json_type == "integer":
        return any(
            isinstance(item, int) and not isinstance(item, bool) and item == target
            for item in items
        )
    if json_type == "number":
        target_num = _as_number(target)
        if target_num is None:
            return False
        return any(
            (item_num := _as_number(item)) is not None and item_num == target_num for item in items
        )
    return any(type(item) is type(target) and item == target for item in items)


def _validate_enum(value: object, json_type: str) -> list[object]:
    if json_type not in {"string", "integer", "number", "boolean"}:
        raise PluginContractError("enum is only supported for scalar configuration properties")
    items = _as_list(value)
    if items is None or not items:
        raise PluginContractError("configuration schema enum must be a nonempty list")
    seen: list[object] = []
    for item in items:
        if not _matches_scalar_type(item, json_type):
            raise PluginContractError("configuration schema enum item does not match property type")
        if _enum_contains(seen, item, json_type):
            raise PluginContractError("configuration schema enum contains duplicate values")
        seen.append(item)
    return items


def _validate_default(value: object, schema: dict[str, object], json_type: str) -> None:
    if json_type == "string":
        if not isinstance(value, str):
            raise PluginContractError("configuration schema default does not match property type")
        if "minLength" in schema and len(value) < cast(int, schema["minLength"]):
            raise PluginContractError("configuration schema default violates minLength")
        if "maxLength" in schema and len(value) > cast(int, schema["maxLength"]):
            raise PluginContractError("configuration schema default violates maxLength")
        if "pattern" in schema and re.search(cast(str, schema["pattern"]), value) is None:
            raise PluginContractError("configuration schema default violates pattern")
    elif json_type == "integer":
        number = _validate_int(value, "configuration schema default does not match property type")
        if "minimum" in schema and number < cast(int, schema["minimum"]):
            raise PluginContractError("configuration schema default violates minimum")
        if "maximum" in schema and number > cast(int, schema["maximum"]):
            raise PluginContractError("configuration schema default violates maximum")
    elif json_type == "number":
        number = _as_number(value)
        if number is None:
            raise PluginContractError("configuration schema default does not match property type")
        if "minimum" in schema and number < cast(float, _as_number(schema["minimum"])):
            raise PluginContractError("configuration schema default violates minimum")
        if "maximum" in schema and number > cast(float, _as_number(schema["maximum"])):
            raise PluginContractError("configuration schema default violates maximum")
    elif json_type == "boolean":
        if not isinstance(value, bool):
            raise PluginContractError("configuration schema default does not match property type")
    elif json_type == "array":
        items = _as_list(value)
        if items is None:
            raise PluginContractError("configuration schema default does not match property type")
        if "minItems" in schema and len(items) < cast(int, schema["minItems"]):
            raise PluginContractError("configuration schema default violates minItems")
        if "maxItems" in schema and len(items) > cast(int, schema["maxItems"]):
            raise PluginContractError("configuration schema default violates maxItems")
    else:
        raise PluginContractError("configuration schema default is unsupported for object fields")
    if "enum" in schema:
        enum_values = cast(list[object], schema["enum"])
        if not _enum_contains(enum_values, value, json_type):
            raise PluginContractError("configuration schema default must be in enum")


def _validate_property_schema(schema: object, *, depth: int) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        raise PluginContractError("configuration schema nesting exceeds supported depth")
    mapping = _as_str_dict(schema)
    if mapping is None:
        raise PluginContractError("configuration schema property must be an object")
    json_type = mapping.get("type")
    if not isinstance(json_type, str) or json_type not in _TYPE_KEYS:
        raise PluginContractError("configuration schema property declares an unsupported type")
    if set(mapping) - _TYPE_KEYS[json_type]:
        raise PluginContractError("configuration schema property uses unsupported keywords")
    if "title" in mapping:
        _validate_nonempty_str(mapping["title"], "configuration schema title must be a string")
    if "description" in mapping:
        _validate_nonempty_str(
            mapping["description"], "configuration schema description must be a string"
        )
    if json_type == "string":
        min_length = (
            _validate_nonnegative_int(
                mapping["minLength"], "configuration schema minLength must be a nonnegative integer"
            )
            if "minLength" in mapping
            else None
        )
        max_length = (
            _validate_nonnegative_int(
                mapping["maxLength"], "configuration schema maxLength must be a nonnegative integer"
            )
            if "maxLength" in mapping
            else None
        )
        if min_length is not None and max_length is not None and min_length > max_length:
            raise PluginContractError("configuration schema minLength exceeds maxLength")
        if "pattern" in mapping:
            pattern = _validate_nonempty_str(
                mapping["pattern"], "configuration schema pattern must be a nonempty string"
            )
            try:
                re.compile(pattern)
            except re.error:
                raise PluginContractError(
                    "configuration schema pattern must be a valid regular expression"
                ) from None
    elif json_type == "integer":
        minimum = (
            _validate_int(mapping["minimum"], "configuration schema minimum must be an integer")
            if "minimum" in mapping
            else None
        )
        maximum = (
            _validate_int(mapping["maximum"], "configuration schema maximum must be an integer")
            if "maximum" in mapping
            else None
        )
        if minimum is not None and maximum is not None and minimum > maximum:
            raise PluginContractError("configuration schema minimum exceeds maximum")
    elif json_type == "number":
        minimum = _as_number(mapping["minimum"]) if "minimum" in mapping else None
        if "minimum" in mapping and minimum is None:
            raise PluginContractError("configuration schema minimum must be a finite number")
        maximum = _as_number(mapping["maximum"]) if "maximum" in mapping else None
        if "maximum" in mapping and maximum is None:
            raise PluginContractError("configuration schema maximum must be a finite number")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise PluginContractError("configuration schema minimum exceeds maximum")
    elif json_type == "array":
        if "items" not in mapping:
            raise PluginContractError("configuration schema array must declare items")
        _validate_property_schema(mapping["items"], depth=depth + 1)
        min_items = (
            _validate_nonnegative_int(
                mapping["minItems"], "configuration schema minItems must be a nonnegative integer"
            )
            if "minItems" in mapping
            else None
        )
        max_items = (
            _validate_nonnegative_int(
                mapping["maxItems"], "configuration schema maxItems must be a nonnegative integer"
            )
            if "maxItems" in mapping
            else None
        )
        if min_items is not None and max_items is not None and min_items > max_items:
            raise PluginContractError("configuration schema minItems exceeds maxItems")
        if "uniqueItems" in mapping and not isinstance(mapping["uniqueItems"], bool):
            raise PluginContractError("configuration schema uniqueItems must be a boolean")
    elif json_type == "object":
        _validate_object_schema(mapping, depth=depth)
    if "enum" in mapping:
        _validate_enum(mapping["enum"], json_type)
    if "default" in mapping:
        _validate_default(mapping["default"], mapping, json_type)


def _validate_object_schema(schema: object, *, depth: int) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        raise PluginContractError("configuration schema nesting exceeds supported depth")
    mapping = _as_str_dict(schema)
    if mapping is None:
        raise PluginContractError("configuration schema must be a JSON object")
    if set(mapping) - _OBJECT_KEYS:
        raise PluginContractError("configuration schema uses unsupported top-level keywords")
    if mapping.get("type") != "object":
        raise PluginContractError("configuration schema must have object type")
    if mapping.get("additionalProperties") is not False:
        raise PluginContractError("configuration schema must reject additional properties")
    if "title" in mapping:
        _validate_nonempty_str(mapping["title"], "configuration schema title must be a string")
    if "description" in mapping:
        _validate_nonempty_str(
            mapping["description"], "configuration schema description must be a string"
        )
    properties = _as_str_dict(mapping.get("properties"))
    if properties is None or not properties:
        raise PluginContractError(
            "configured source providers must publish a nonempty configuration schema"
        )
    for name, property_schema in properties.items():
        if not _PROPERTY_NAME.fullmatch(name):
            raise PluginContractError("configuration schema property name is invalid")
        _validate_property_schema(property_schema, depth=depth + 1)
    if "required" in mapping:
        required = _as_list(mapping["required"])
        if required is None:
            raise PluginContractError("configuration schema required field must be a list")
        seen: set[str] = set()
        for name in required:
            if not isinstance(name, str) or name not in properties or name in seen:
                raise PluginContractError(
                    "configuration schema required entries must name unique declared properties"
                )
            seen.add(name)


def validate_provider_configuration_schema(schema: object) -> None:
    """Validate a configured source provider's public JSON Schema using stdlib checks."""
    _validate_object_schema(schema, depth=0)
    try:
        json.dumps(schema, allow_nan=False)
    except TypeError, ValueError:
        raise PluginContractError("configuration schema must be valid JSON") from None


def _validate_common(
    manifest: PluginManifest, plugin_id: str, granted_permissions: frozenset[str]
) -> None:
    if (
        manifest.id != plugin_id
        or not _PLUGIN_ID.fullmatch(manifest.id)
        or manifest.contract_version != CONTRACT_VERSION
    ):
        raise PluginContractError("plugin contract version or identity is incompatible")
    if not _SEMVER.fullmatch(manifest.version):
        raise PluginContractError("plugin version must be semantic versioning")
    if manifest.required_permissions - KNOWN_PERMISSIONS:
        raise PluginContractError("plugin declares unknown permissions")
    if not manifest.required_permissions <= granted_permissions:
        raise PluginContractError("plugin permissions were not granted")


def validate_provider_manifest(
    manifest: PluginManifest, granted_permissions: frozenset[str]
) -> None:
    """Validate metadata, lifecycle, and public schema for a configured source provider."""
    _validate_common(manifest, manifest.id, granted_permissions)
    if manifest.kind != "configured_source_provider":
        raise PluginContractError("configured source provider manifest kind is incompatible")
    if manifest.source_kind is None or not _SOURCE_KIND.fullmatch(manifest.source_kind):
        raise PluginContractError("configured source provider must declare a valid source kind")
    if manifest.capabilities - PROVIDER_CAPABILITIES:
        raise PluginContractError("plugin declares unknown capabilities")
    if "observe" not in manifest.capabilities:
        raise PluginContractError("configured source providers must declare observe capability")
    if (
        "diagnostics" in manifest.capabilities
        and "radio:command" not in manifest.required_permissions
    ):
        raise PluginContractError("diagnostic providers must declare radio command permission")
    if manifest.lifecycle != CONFIGURED_SOURCE_LIFECYCLE:
        raise PluginContractError("plugin lifecycle is incompatible")
    validate_provider_configuration_schema(manifest.configuration_schema)


class PluginLoader:
    def __init__(self, factories: Mapping[str, AdapterFactory]) -> None:
        self._factories = dict(factories)
        self._loaded: tuple[ObservationAdapter, ...] = ()
        self._providers: tuple[PluginManifest, ...] = ()

    def register_provider(
        self, manifest: PluginManifest, granted_permissions: frozenset[str]
    ) -> None:
        """Register a trusted configured-source provider without a fixture adapter."""
        if manifest.id in {item.id for item in self.manifests()}:
            raise PluginContractError("duplicate plugin registration")
        validate_provider_manifest(manifest, granted_permissions)
        if manifest.source_kind in {item.source_kind for item in self._providers}:
            raise PluginContractError("duplicate configured source kind")
        self._providers = (*self._providers, manifest)

    @staticmethod
    def _validate_fixture(
        manifest: PluginManifest, plugin_id: str, granted_permissions: frozenset[str]
    ) -> None:
        _validate_common(manifest, plugin_id, granted_permissions)
        if manifest.kind != "fixture_adapter":
            raise PluginContractError("fixture adapter manifest kind is incompatible")
        if manifest.source_kind is not None:
            raise PluginContractError("fixture adapters cannot declare a configured source kind")
        if manifest.capabilities - FIXTURE_CAPABILITIES:
            raise PluginContractError("plugin declares unknown capabilities")
        if manifest.lifecycle != FIXTURE_ADAPTER_LIFECYCLE:
            raise PluginContractError("plugin lifecycle is incompatible")
        if manifest.configuration_schema != EMPTY_CONFIGURATION_SCHEMA:
            raise PluginContractError(
                "foundation adapters must use the supported empty configuration"
            )

    def load(
        self, ids: Sequence[str], granted_permissions: frozenset[str]
    ) -> tuple[ObservationAdapter, ...]:
        if len(ids) != len(set(ids)):
            raise PluginContractError("duplicate plugin registration")
        loaded: list[ObservationAdapter] = []
        for plugin_id in ids:
            factory = self._factories.get(plugin_id)
            if factory is None:
                raise PluginContractError("plugin is not in the trusted registry")
            adapter = factory()
            manifest = adapter.manifest
            if plugin_id in {item.id for item in self._providers}:
                raise PluginContractError("duplicate plugin registration")
            self._validate_fixture(manifest, plugin_id, granted_permissions)
            loaded.append(adapter)
        self._loaded = tuple(loaded)
        return self._loaded

    def providers(self) -> tuple[PluginManifest, ...]:
        return self._providers

    def manifests(self) -> tuple[PluginManifest, ...]:
        return (*self._providers, *(adapter.manifest for adapter in self._loaded))
