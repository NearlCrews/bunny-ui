"""The configuration that a client of a virtual node receives, without its secrets.

A real radio sends its private key and its network passwords to any connected client. A
capture removes them in the process that owns the radio, so no other process ever holds
them. Channel keys stay, because an app needs them to show and share a channel.
"""

from contextlib import suppress
from dataclasses import dataclass, field

from google.protobuf.message import DecodeError

from bunnyui_meshtastic.cached_packets import CACHED_KINDS, cached_packet_id, state_kind
from bunnyui_meshtastic.generated.meshtastic import (
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)

CONFIG_ONLY_NONCE = 69420
NODES_ONLY_NONCE = 69421
MAX_NODES = 10_000
MAX_SECTIONS = 512
MAX_CACHED_PACKETS = 40_000

_REPLAYED = frozenset(
    {
        "my_info",
        "deviceuiConfig",
        "metadata",
        "region_presets",
        "channel",
        "config",
        "moduleConfig",
        "node_info",
        "fileInfo",
    }
)
# Each section that loses a field in the replay, and the fields that it loses. A client
# that saves such a section returns it without them, so a save must restore them.
REDACTED_CONFIG = {
    "security": ("private_key", "admin_key"),
    "network": ("wifi_psk",),
    "bluetooth": ("fixed_pin",),
    "device_ui": ("pin_code",),
}
REDACTED_MODULES = {"mqtt": ("password",)}


def redact(source: mesh_pb2.FromRadio) -> mesh_pb2.FromRadio | None:
    """Return a copy that any client may read, or None for a frame that no client gets.

    Unknown fields are dropped. A newer firmware could otherwise disclose a secret whose
    policy nobody has reviewed.
    """
    kind = source.WhichOneof("payload_variant")
    if kind not in _REPLAYED:
        return None
    result = mesh_pb2.FromRadio()
    result.CopyFrom(source)
    result.DiscardUnknownFields()
    if kind == "config":
        section = result.config.WhichOneof("payload_variant")
        if section is None:
            return None
        for name in REDACTED_CONFIG.get(section, ()):
            getattr(result.config, section).ClearField(name)
    elif kind == "moduleConfig":
        section = result.moduleConfig.WhichOneof("payload_variant")
        if section is None:
            return None
        for name in REDACTED_MODULES.get(section, ()):
            getattr(result.moduleConfig, section).ClearField(name)
        if section == "mqtt":
            # An app that sees the proxy enabled opens its own competing broker session.
            result.moduleConfig.mqtt.proxy_to_client_enabled = False
    elif kind == "deviceuiConfig":
        result.deviceuiConfig.ClearField("pin_code")
    return result


@dataclass
class ClientSnapshot:
    """One complete configuration, as serialized `FromRadio` messages in the radio's order."""

    own_node: int
    # Everything before the records of other nodes, and the file list that follows them.
    sections: list[bytes] = field(repr=False)
    nodes: dict[int, bytes] = field(default_factory=dict[int, bytes], repr=False)
    files: list[bytes] = field(default_factory=list[bytes], repr=False)
    # Position and environmental telemetry have the same firmware kind on different ports.
    cached: dict[tuple[int, int, int], bytes] = field(
        default_factory=dict[tuple[int, int, int], bytes], repr=False
    )

    def replay(self, nonce: int, *, only: frozenset[int] | None = None) -> tuple[bytes, ...]:
        """Answer one configuration request, as the pinned firmware answers it.

        `only` limits the records of other nodes, for an endpoint that names one target.
        """
        nodes = [body for number, body in self.nodes.items() if only is None or number in only]
        if nonce == NODES_ONLY_NONCE:
            result = [*self._own_record(), *nodes]
        elif nonce == CONFIG_ONLY_NONCE:
            result = [*self.sections, *self.files]
        else:
            result = [*self.sections, *nodes, *self.files]
        result.append(mesh_pb2.FromRadio(config_complete_id=nonce).SerializeToString())
        if nonce != CONFIG_ONLY_NONCE:
            result.extend(
                body
                for (sender, _port, _kind), body in self.cached.items()
                if only is None or sender in only or sender == self.own_node
            )
        return tuple(result)

    def keep_cached(self, packet: mesh_pb2.MeshPacket, kind: int) -> None:
        """Keep the latest rebuilt packet of one sender and kind."""
        key = (int(getattr(packet, "from")), packet.decoded.portnum, kind)
        if key in self.cached or len(self.cached) < MAX_CACHED_PACKETS:
            self.cached[key] = mesh_pb2.FromRadio(packet=packet).SerializeToString()

    def keep_received(self, packet: mesh_pb2.MeshPacket) -> None:
        """Advance the record of a node that the radio just heard, between two readings."""
        sender = int(getattr(packet, "from"))
        if sender in {0, 0xFFFFFFFF, self.own_node} or not packet.HasField("rx_time"):
            return
        known = self.nodes.get(sender)
        if known is None and len(self.nodes) >= MAX_NODES:
            return
        node = (
            mesh_pb2.FromRadio.FromString(known).node_info
            if known is not None
            else mesh_pb2.NodeInfo(num=sender)
        )
        if packet.rx_time < node.last_heard:
            return
        node.last_heard = packet.rx_time
        node.via_mqtt = packet.via_mqtt
        # Only a packet from the air measures the signal, and shows that this radio hears the
        # node on its current LoRa settings. The iPhone app labels every other node as unheard.
        over_air = packet.transport_mechanism == mesh_pb2.MeshPacket.TRANSPORT_LORA
        if over_air and packet.HasField("rx_rssi"):
            node.snr = packet.rx_snr
            node.heard_on_current_lora = True
        if packet.hop_start and packet.hop_start >= packet.hop_limit:
            node.hops_away = packet.hop_start - packet.hop_limit
        fresh: int | None = None
        if packet.WhichOneof("payload_variant") == "decoded":
            node.channel = packet.channel
            # An unreadable claim changes nothing except that the node was heard.
            with suppress(DecodeError):
                fresh = _apply(node, packet.decoded)
        self.nodes[sender] = mesh_pb2.FromRadio(node_info=node).SerializeToString()
        self._advance_cached(sender, packet, fresh)

    def _advance_cached(self, sender: int, heard: mesh_pb2.MeshPacket, fresh: int | None) -> None:
        """Restamp the rebuilt packets of a node, as the firmware does for each configuration.

        An app takes the time of the last packet that it reads as the time that a node was
        heard. A packet from the first reading would set every node back to that time.
        """
        for port, kind in CACHED_KINDS:
            key = (sender, port, kind)
            body = self.cached.get(key)
            if body is None:
                continue
            packet = mesh_pb2.FromRadio.FromString(body).packet
            packet.rx_time = heard.rx_time
            packet.id = cached_packet_id(sender, heard.rx_time, kind)
            packet.via_mqtt = heard.via_mqtt
            if heard.hop_start and heard.hop_start >= heard.hop_limit:
                packet.hop_start, packet.hop_limit = heard.hop_start, heard.hop_limit
            if port == heard.decoded.portnum and kind == fresh:
                packet.decoded.payload = heard.decoded.payload
            self.cached[key] = mesh_pb2.FromRadio(packet=packet).SerializeToString()

    def messages(self, variant: str) -> tuple[mesh_pb2.FromRadio, ...]:
        """Return the replayed messages of one kind, for an emulated reading."""
        parsed = (mesh_pb2.FromRadio.FromString(body) for body in self.sections)
        return tuple(item for item in parsed if item.WhichOneof("payload_variant") == variant)

    def _own_record(self) -> tuple[bytes, ...]:
        return tuple(item.SerializeToString() for item in self.messages("node_info"))


def _apply(node: mesh_pb2.NodeInfo, data: mesh_pb2.Data) -> int | None:
    """Update a node and identify any replacement cache payload. Requests carry no state."""
    if data.portnum == portnums_pb2.NODEINFO_APP:
        user = mesh_pb2.User.FromString(data.payload)
        if user.ListFields():
            user.public_key = user.public_key or node.user.public_key
            node.user.CopyFrom(user)
    elif data.portnum == portnums_pb2.POSITION_APP:
        position = mesh_pb2.Position.FromString(data.payload)
        if position.HasField("latitude_i") and position.HasField("longitude_i"):
            node.position.CopyFrom(position)
            return data.portnum
    elif data.portnum == portnums_pb2.TELEMETRY_APP:
        telemetry = telemetry_pb2.Telemetry.FromString(data.payload)
        variant = telemetry.WhichOneof("variant")
        if (
            variant in {"device_metrics", "environment_metrics"}
            and getattr(telemetry, variant).ByteSize()
        ):
            if variant == "device_metrics":
                node.device_metrics.CopyFrom(telemetry.device_metrics)
            return state_kind(data)
    elif (
        data.portnum == portnums_pb2.NODE_STATUS_APP
        and mesh_pb2.StatusMessage.FromString(data.payload).status
    ):
        return data.portnum
    return None


class SnapshotCapture:
    """Collect one configuration response, and publish it only when it completes."""

    def __init__(self) -> None:
        self._open: ClientSnapshot | None = None

    def add(self, message: mesh_pb2.FromRadio) -> None:
        kind = message.WhichOneof("payload_variant")
        if kind == "my_info":
            # The pinned firmware begins every response with this record.
            self._open = ClientSnapshot(message.my_info.my_node_num, [])
        current = self._open
        shown = redact(message) if current is not None else None
        if current is None or shown is None:
            return
        body = shown.SerializeToString(deterministic=True)
        if kind == "node_info" and message.node_info.num != current.own_node:
            if len(current.nodes) < MAX_NODES:
                current.nodes[message.node_info.num] = body
        elif len(current.sections) + len(current.files) < MAX_SECTIONS:
            (current.files if kind == "fileInfo" else current.sections).append(body)

    def complete(self) -> ClientSnapshot | None:
        done, self._open = self._open, None
        return done
