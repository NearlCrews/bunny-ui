"""First-party MeshCore source provider: observation, and the name of a tested radio."""

from bunnyui.domain.plugins import CONFIGURED_SOURCE_LIFECYCLE, CONTRACT_VERSION, PluginManifest

__all__ = ["CONFIGURATION_SCHEMA", "MANIFEST"]

CONFIGURATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "title": "MeshCore public source configuration",
    "description": (
        "Public settings for a MeshCore companion radio, a packet-logging repeater, or a "
        "stock repeater that reports status only. Repeater sources use serial or TCP. Host "
        "device allowlists and Bluetooth access are managed separately."
    ),
    "additionalProperties": False,
    "required": [
        "name",
        "network_id",
        "source_type",
        "transport",
        "endpoint",
        "expected_public_key",
    ],
    "properties": {
        "name": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
        },
        "network_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 46,
            "pattern": r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,45}$",
        },
        "source_type": {
            "type": "string",
            "enum": ["companion", "repeater_log", "repeater_status"],
        },
        "transport": {
            "type": "string",
            "enum": ["serial", "tcp", "ble"],
        },
        "endpoint": {
            "type": "string",
            "minLength": 1,
            "maxLength": 253,
        },
        "expected_public_key": {
            "type": "string",
            "minLength": 64,
            "maxLength": 64,
            "pattern": r"^[0-9a-fA-F]{64}$",
        },
        "port": {
            "type": "integer",
            "minimum": 1,
            "maximum": 65535,
            "default": 5000,
        },
        "baudrate": {
            "type": "integer",
            "enum": [9600, 38400, 57600, 115200],
            "default": 115200,
        },
        "enabled": {
            "type": "boolean",
            "default": False,
        },
        "ingress_per_second": {
            "type": "integer",
            "minimum": 1,
            "maximum": 1000,
            "default": 100,
        },
        "operation_timeout_seconds": {
            "type": "number",
            "minimum": 2,
            "maximum": 60,
            "default": 15,
        },
        "handshake_timeout_seconds": {
            "type": "number",
            "minimum": 15,
            "maximum": 300,
            "default": 90,
        },
    },
}

MANIFEST = PluginManifest(
    id="bunnyui.meshcore",
    version="1.0.0",
    contract_version=CONTRACT_VERSION,
    configuration_schema=CONFIGURATION_SCHEMA,
    capabilities=frozenset({"observe"}),
    required_permissions=frozenset({"observe:read"}),
    lifecycle=CONFIGURED_SOURCE_LIFECYCLE,
    kind="configured_source_provider",
    source_kind="meshcore",
)
