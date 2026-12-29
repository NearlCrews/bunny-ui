"""First-party direct Meshtastic transport provider."""

from bunnyui.domain.plugins import CONFIGURED_SOURCE_LIFECYCLE, CONTRACT_VERSION, PluginManifest

__all__ = ["CONFIGURATION_SCHEMA", "MANIFEST"]

CONFIGURATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "title": "Direct Meshtastic public source configuration",
    "description": (
        "Public serial, Bluetooth, and TCP transport settings for a direct Meshtastic "
        "source. Host device allowlists, Bluetooth access, and channel keys are managed "
        "separately."
    ),
    "additionalProperties": False,
    "required": ["name", "network_id", "transport", "endpoint", "expected_node_id"],
    "properties": {
        "mqtt_command_radio": {
            "type": "boolean",
            "default": False,
            "description": "Explicitly allow this physical radio for MQTT-only targets.",
        },
        "mqtt_proxy_enabled": {
            "type": "boolean",
            "default": False,
            "description": "Relay scoped firmware MQTT traffic through the owned radio session.",
        },
        "mqtt_proxy_broker": {
            "type": "string",
            "maxLength": 260,
            "default": "",
            "description": (
                "Approved broker host or host:port, without credentials or a URL scheme."
            ),
        },
        "mqtt_proxy_allow_insecure": {
            "type": "boolean",
            "default": False,
            "description": "Explicitly permit a private unencrypted broker connection.",
        },
        "name": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
        },
        "network_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "pattern": r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}$",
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
        "expected_node_id": {
            "type": "string",
            "pattern": r"^![0-9a-fA-F]{8}$",
        },
        "port": {
            "type": "integer",
            "minimum": 1,
            "maximum": 65535,
            "default": 4403,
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
    id="bunnyui.meshtastic_direct",
    version="1.0.0",
    contract_version=CONTRACT_VERSION,
    configuration_schema=CONFIGURATION_SCHEMA,
    capabilities=frozenset({"observe", "diagnostics"}),
    required_permissions=frozenset({"observe:read", "radio:command"}),
    lifecycle=CONFIGURED_SOURCE_LIFECYCLE,
    kind="configured_source_provider",
    source_kind="direct",
)
