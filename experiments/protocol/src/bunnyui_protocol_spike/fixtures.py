"""Synthetic fixture construction guided by independently reviewed firmware order."""

from .generated.meshtastic import channel_pb2, mesh_pb2
from .snapshot import Snapshot

DEMO_NODE = 0x12345678
DEMO_OTHER = 0x23456789
DEMO_NONCE = 305419896
CONFIG_SECTIONS = (
    "device",
    "position",
    "power",
    "network",
    "display",
    "lora",
    "bluetooth",
    "security",
    "sessionkey",
    "device_ui",
)
MODULE_SECTIONS = (
    "mqtt",
    "serial",
    "external_notification",
    "store_forward",
    "range_test",
    "telemetry",
    "canned_message",
    "audio",
    "remote_hardware",
    "neighbor_info",
    "ambient_lighting",
    "detection_sensor",
    "paxcounter",
    "statusmessage",
    "traffic_management",
    "tak",
    "mesh_beacon",
)


def handshake() -> list[mesh_pb2.FromRadio]:
    """Return fictional data, not a recording and not independent wire evidence."""
    my_info = mesh_pb2.FromRadio()
    my_info.my_info.my_node_num = DEMO_NODE
    my_info.my_info.nodedb_count = 2
    ui = mesh_pb2.FromRadio()
    ui.deviceuiConfig.pin_code = 831274
    own = mesh_pb2.FromRadio()
    own.node_info.num = DEMO_NODE
    own.node_info.user.id = "!12345678"
    own.node_info.user.long_name = "Fixture Base"
    own.node_info.user.short_name = "FXTR"
    metadata = mesh_pb2.FromRadio()
    metadata.metadata.firmware_version = "2.8.3.65961e2-fixture"
    presets = mesh_pb2.FromRadio()
    presets.region_presets.SetInParent()
    messages = [my_info, ui, own, metadata, presets]
    for index in range(8):
        message = mesh_pb2.FromRadio()
        message.channel.index = index
        if index == 0:
            message.channel.role = channel_pb2.Channel.PRIMARY
            message.channel.settings.name = "Fixture"
            message.channel.settings.psk = b"\x01"
        messages.append(message)
    for section in CONFIG_SECTIONS:
        message = mesh_pb2.FromRadio()
        getattr(message.config, section).SetInParent()
        if section == "security":
            # Deliberately fictional sentinels used to prove redaction.
            message.config.security.private_key = b"fixture-private-key"
            message.config.security.admin_key.append(b"fixture-admin-key")
            message.config.security.public_key = b"fixture-public-key"
        if section == "network":
            message.config.network.wifi_psk = "fixture-wifi-password"
        if section == "bluetooth":
            message.config.bluetooth.fixed_pin = 938172
        if section == "device_ui":
            message.config.device_ui.pin_code = 748193
        messages.append(message)
    for section in MODULE_SECTIONS:
        message = mesh_pb2.FromRadio()
        getattr(message.moduleConfig, section).SetInParent()
        if section == "mesh_beacon":
            message.moduleConfig.mesh_beacon.broadcast_offer_channel.psk = b"\x01"
        if section == "mqtt":
            message.moduleConfig.mqtt.password = "fixture-mqtt-password"
            message.moduleConfig.mqtt.proxy_to_client_enabled = True
        messages.append(message)
    other = mesh_pb2.FromRadio()
    other.node_info.num = DEMO_OTHER
    other.node_info.user.id = "!23456789"
    other.node_info.user.long_name = "Fixture Remote"
    messages.extend([other, mesh_pb2.FromRadio(config_complete_id=DEMO_NONCE)])
    return messages


def snapshot() -> Snapshot:
    """Construct the snapshot once, without a physical radio dependency."""
    return Snapshot.capture(handshake(), DEMO_NONCE)
