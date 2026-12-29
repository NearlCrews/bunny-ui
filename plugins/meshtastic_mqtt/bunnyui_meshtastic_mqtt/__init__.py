"""First-party Meshtastic MQTT observation decoder using only public core contracts."""

from bunnyui.domain.plugins import CONFIGURED_SOURCE_LIFECYCLE, CONTRACT_VERSION, PluginManifest

from bunnyui_meshtastic_mqtt.decoder import decode

__all__ = ["CONFIGURATION_SCHEMA", "MANIFEST", "decode"]

CONFIGURATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "title": "Meshtastic MQTT public source configuration",
    "description": (
        "Public subscription settings for a Meshtastic MQTT source. Broker credentials "
        "and channel keys are managed separately as write-only secrets."
    ),
    "additionalProperties": False,
    "required": ["name", "network_id", "hostname", "topics"],
    "properties": {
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
        "hostname": {
            "type": "string",
            "minLength": 1,
            "maxLength": 253,
        },
        "topics": {
            "type": "array",
            "minItems": 1,
            "maxItems": 16,
            "uniqueItems": True,
            "items": {
                "type": "string",
                "minLength": 1,
                "maxLength": 256,
            },
        },
        "port": {
            "type": "integer",
            "minimum": 1,
            "maximum": 65535,
            "default": 8883,
        },
        "tls": {
            "type": "boolean",
            "default": True,
        },
        "allow_insecure": {
            "type": "boolean",
            "default": False,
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
    },
}

MANIFEST = PluginManifest(
    id="bunnyui.meshtastic_mqtt",
    version="1.0.0",
    contract_version=CONTRACT_VERSION,
    configuration_schema=CONFIGURATION_SCHEMA,
    capabilities=frozenset({"observe", "validate_connection"}),
    required_permissions=frozenset({"observe:read"}),
    lifecycle=CONFIGURED_SOURCE_LIFECYCLE,
    kind="configured_source_provider",
    source_kind="mqtt",
)
