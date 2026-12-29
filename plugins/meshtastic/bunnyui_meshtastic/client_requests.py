"""What a virtual node does with each request of a connected app.

The port has no sign-in, so every app is an untrusted caller. A request that this module
does not name is refused, and never reaches the radio.
"""

from dataclasses import dataclass, field

from bunnyui.domain.command_routing import MAX_CLIENT_TEXT_BYTES, Operation, TelemetryKind
from google.protobuf.message import DecodeError

from bunnyui_meshtastic.client_snapshot import ClientSnapshot
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    module_config_pb2,
    portnums_pb2,
    telemetry_pb2,
)

BROADCAST = 0xFFFFFFFF
_ERROR = mesh_pb2.Routing
_DIAGNOSTICS = {
    portnums_pb2.TRACEROUTE_APP: Operation.TRACEROUTE,
    portnums_pb2.NODEINFO_APP: Operation.REQUEST_NODE_INFO,
    portnums_pb2.POSITION_APP: Operation.REQUEST_POSITION,
    portnums_pb2.TELEMETRY_APP: Operation.REQUEST_TELEMETRY,
    portnums_pb2.NEIGHBORINFO_APP: Operation.REQUEST_NEIGHBOR_INFO,
}
# Writes that an administrator can allow for one hour. Everything else about the device,
# including its keys, stays refused.
_ADMINISTRATION = frozenset(
    {"set_owner", "set_config", "set_module_config", "set_channel"}
    | {"begin_edit_settings", "commit_edit_settings"}
)
_PRIVATE_SECTIONS = frozenset({"security", "sessionkey", "device_ui"})
# The pinned apps send these by themselves, so a refusal is not worth an operator's time.
_ROUTINE = frozenset(
    {"add_contact", "get_canned_message_module_messages_request", "get_ringtone_request"}
)


@dataclass(frozen=True)
class Handshake:
    nonce: int


@dataclass(frozen=True)
class Heartbeat:
    """A sign of life. BunnyUI answers it, and the radio never sees it."""


@dataclass(frozen=True)
class Leave:
    pass


@dataclass(frozen=True)
class Accepted:
    """A request that BunnyUI confirms and does not pass on, such as setting the clock."""

    packet_id: int
    want_ack: bool


@dataclass(frozen=True)
class Reading:
    """An administration request that the redacted snapshot answers."""

    packet_id: int
    answer: admin_pb2.AdminMessage = field(repr=False)


@dataclass(frozen=True)
class Refused:
    """`kind` names the request, and never contains any of its content."""

    kind: str
    packet_id: int = 0
    error: int = _ERROR.NOT_AUTHORIZED
    recorded: bool = True


@dataclass(frozen=True)
class Transmission:
    """One packet for the shared command queue, still under every limit of that queue."""

    operation: Operation
    target: int
    # Zero asks BunnyUI to choose the ID.
    packet_id: int
    channel: int
    want_ack: bool
    hop_limit: int | None = None
    text: str | None = field(default=None, repr=False)
    reply_to: int | None = None
    tapback: bool = False
    pki_encrypted: bool = False
    target_key: str | None = None
    telemetry: TelemetryKind = TelemetryKind.DEVICE


@dataclass(frozen=True)
class Administration:
    """A settings write that the endpoint allows at present."""

    kind: str
    packet_id: int
    message: admin_pb2.AdminMessage = field(repr=False)


type ClientRequest = (
    Handshake | Heartbeat | Leave | Accepted | Reading | Refused | Transmission | Administration
)


class UnreadableRequest(ValueError):
    """The bytes are not a client message. The session counts these and then closes."""


def read_request(
    payload: bytes,
    snapshot: ClientSnapshot | None,
    *,
    target: int | None = None,
    administration: bool = False,
) -> ClientRequest:
    """Decide one request. `target` limits an endpoint to one remote node."""
    try:
        message = mesh_pb2.ToRadio.FromString(payload)
    except DecodeError:
        raise UnreadableRequest from None
    kind = message.WhichOneof("payload_variant")
    if kind == "want_config_id":
        return Handshake(message.want_config_id)
    if kind == "heartbeat":
        # A radio would answer nonce 1 with a transmission. BunnyUI never does.
        return Heartbeat()
    if kind == "disconnect":
        return Leave()
    if kind == "packet":
        return _packet(message.packet, snapshot, target, administration)
    if kind == "mqttClientProxyMessage":
        return Refused("mqtt_proxy")
    if kind == "xmodemPacket":
        return Refused("file_transfer")
    return Refused("unknown_message")


def _packet(
    packet: mesh_pb2.MeshPacket,
    snapshot: ClientSnapshot | None,
    target: int | None,
    administration: bool,
) -> ClientRequest:
    if packet.WhichOneof("payload_variant") != "decoded":
        return Refused("encrypted_packet", packet.id)
    if snapshot is None:
        return Refused("radio_unavailable", packet.id, _ERROR.NO_INTERFACE, recorded=False)
    own = snapshot.own_node
    if getattr(packet, "from") not in {0, own}:
        # The radio sends under its own identity only, so an app cannot claim another.
        return Refused("other_sender", packet.id)
    data = packet.decoded
    if data.portnum == portnums_pb2.ADMIN_APP:
        if packet.to != own:
            return Refused("remote_administration", packet.id)
        return _administration(packet, snapshot, administration)
    if data.portnum == portnums_pb2.TEXT_MESSAGE_APP:
        return _limited(_text(packet, snapshot), target)
    operation = _DIAGNOSTICS.get(data.portnum)
    if operation is None:
        return Refused(_port_name(data.portnum), packet.id)
    if not data.want_response:
        # An announcement of the phone's own position, name, or measurements.
        return Refused(f"{_port_name(data.portnum)}_announcement", packet.id)
    if packet.to == own:
        # Android asks its own radio for measurements after each connection.
        return Refused("own_radio_request", packet.id, _ERROR.NO_RESPONSE, recorded=False)
    if packet.to in {0, BROADCAST}:
        return Refused("broadcast_request", packet.id)
    kind = TelemetryKind.DEVICE
    if operation is Operation.REQUEST_TELEMETRY:
        try:
            wanted = telemetry_pb2.Telemetry.FromString(data.payload).WhichOneof("variant")
            kind = TelemetryKind(wanted or TelemetryKind.DEVICE)
        except DecodeError, ValueError:
            return Refused("unknown_measurement", packet.id, _ERROR.BAD_REQUEST)
    return _limited(_transmission(packet, snapshot, operation, telemetry=kind), target)


def _limited(request: Transmission | Refused, target: int | None) -> ClientRequest:
    if isinstance(request, Transmission) and target is not None and request.target != target:
        return Refused("other_target", request.packet_id)
    return request


def _text(packet: mesh_pb2.MeshPacket, snapshot: ClientSnapshot) -> Transmission | Refused:
    data = packet.decoded
    if packet.to in {0, snapshot.own_node}:
        return Refused("own_radio_message", packet.id, _ERROR.BAD_REQUEST)
    if len(data.payload) > MAX_CLIENT_TEXT_BYTES:
        return Refused("message_too_long", packet.id, _ERROR.TOO_LARGE)
    try:
        text = data.payload.decode()
    except UnicodeDecodeError:
        text = ""
    if not text or "\0" in text or (data.emoji and not data.reply_id):
        return Refused("unreadable_message", packet.id, _ERROR.BAD_REQUEST)
    broadcast = packet.to == BROADCAST
    return _transmission(
        packet,
        snapshot,
        Operation.CHANNEL_TEXT if broadcast else Operation.DIRECT_TEXT,
        text=text,
        reply_to=data.reply_id or None,
        tapback=bool(data.emoji),
    )


def _transmission(
    packet: mesh_pb2.MeshPacket,
    snapshot: ClientSnapshot,
    operation: Operation,
    *,
    text: str | None = None,
    reply_to: int | None = None,
    tapback: bool = False,
    telemetry: TelemetryKind = TelemetryKind.DEVICE,
) -> Transmission | Refused:
    if packet.channel not in _enabled_channels(snapshot):
        return Refused("unknown_channel", packet.id, _ERROR.NO_CHANNEL)
    if packet.pki_encrypted and len(packet.public_key) not in {0, 32}:
        return Refused("invalid_public_key", packet.id, _ERROR.PKI_FAILED)
    configured = _hop_limit(snapshot)
    # Apple leaves the value at zero and expects the radio's own limit. A lower choice of
    # the app is kept, and a higher one is not.
    lower = 0 < packet.hop_limit < configured
    return Transmission(
        operation=operation,
        target=packet.to,
        packet_id=packet.id,
        channel=packet.channel,
        want_ack=packet.want_ack,
        hop_limit=packet.hop_limit if lower else None,
        text=text,
        reply_to=reply_to,
        tapback=tapback,
        pki_encrypted=packet.pki_encrypted,
        target_key=packet.public_key.hex() if packet.pki_encrypted and packet.public_key else None,
        telemetry=telemetry,
    )


def _enabled_channels(snapshot: ClientSnapshot) -> frozenset[int]:
    return frozenset(
        item.channel.index for item in snapshot.messages("channel") if item.channel.role in {1, 2}
    )


def _hop_limit(snapshot: ClientSnapshot) -> int:
    for item in snapshot.messages("config"):
        if item.config.HasField("lora"):
            return item.config.lora.hop_limit
    return 0


def _administration(
    packet: mesh_pb2.MeshPacket, snapshot: ClientSnapshot, administration: bool
) -> ClientRequest:
    try:
        message = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
    except DecodeError:
        return Refused("unreadable_administration", packet.id, _ERROR.BAD_REQUEST)
    kind = message.WhichOneof("payload_variant")
    if kind is None:
        return Refused("unknown_administration", packet.id)
    if kind == "set_time_only":
        return Accepted(packet.id, packet.want_ack)
    if kind.endswith("_request"):
        answer = _reading(kind, message, snapshot)
        if answer is not None:
            return Reading(packet.id, answer)
    if administration and kind in _ADMINISTRATION and _writable(kind, message):
        return Administration(kind, packet.id, message)
    routine = kind in _ROUTINE or _sets_time_zone(message, snapshot)
    if kind == "set_config":
        section = message.set_config.WhichOneof("payload_variant")
        if section in _PRIVATE_SECTIONS:
            # Nobody can allow these, so an app and an operator must be able to tell.
            kind = f"set_{section}_config"
    return Refused(kind, packet.id, recorded=not routine)


def _sets_time_zone(message: admin_pb2.AdminMessage, snapshot: ClientSnapshot) -> bool:
    """The iPhone app writes the phone's time zone by itself when the radio has none."""
    section = config_pb2.Config()
    section.CopyFrom(message.set_config)
    if not section.device.tzdef:
        return False
    section.device.tzdef = ""
    return section in [item.config for item in snapshot.messages("config")]


def _writable(kind: str, message: admin_pb2.AdminMessage) -> bool:
    if kind == "set_config":
        section = message.set_config.WhichOneof("payload_variant")
        return section is not None and section not in _PRIVATE_SECTIONS
    if kind == "set_module_config":
        return message.set_module_config.WhichOneof("payload_variant") is not None
    return True


def _reading(
    kind: str, message: admin_pb2.AdminMessage, snapshot: ClientSnapshot
) -> admin_pb2.AdminMessage | None:
    """Answer from what the radio already reported. An unknown value has no answer."""
    answer = admin_pb2.AdminMessage()
    if kind == "get_owner_request":
        for item in snapshot.messages("node_info"):
            answer.get_owner_response.CopyFrom(item.node_info.user)
            return answer
    elif kind == "get_device_metadata_request":
        for item in snapshot.messages("metadata"):
            answer.get_device_metadata_response.CopyFrom(item.metadata)
            return answer
    elif kind == "get_ui_config_request":
        for item in snapshot.messages("deviceuiConfig"):
            answer.get_ui_config_response.CopyFrom(item.deviceuiConfig)
            return answer
    elif kind == "get_channel_request":
        for item in snapshot.messages("channel"):
            # The request counts channels from one.
            if item.channel.index + 1 == message.get_channel_request:
                answer.get_channel_response.CopyFrom(item.channel)
                return answer
    elif kind == "get_config_request":
        section = _section(config_pb2.Config, message.get_config_request)
        for item in snapshot.messages("config"):
            if section is not None and item.config.HasField(section):
                answer.get_config_response.CopyFrom(item.config)
                return answer
    elif kind == "get_module_config_request":
        section = _section(module_config_pb2.ModuleConfig, message.get_module_config_request)
        for item in snapshot.messages("moduleConfig"):
            if section is not None and item.moduleConfig.HasField(section):
                answer.get_module_config_response.CopyFrom(item.moduleConfig)
                return answer
    elif kind == "get_device_connection_status_request":
        # An app asks for this when it opens the network settings. The greeting holds no such
        # status, and an empty one tells the app nothing, including the radio's addresses.
        answer.get_device_connection_status_response.SetInParent()
        return answer
    return None


def _section(
    message: type[config_pb2.Config] | type[module_config_pb2.ModuleConfig], kind: int
) -> str | None:
    """Both request enumerations follow the field order of their message, from zero."""
    found = message.DESCRIPTOR.fields_by_number.get(kind + 1)
    return found.name if found is not None else None


def _port_name(port: int) -> str:
    try:
        return portnums_pb2.PortNum.Name(port).lower().removesuffix("_app")
    except ValueError:
        return "unknown_port"


def with_packet_id(payload: bytes, packet_id: int) -> bytes:
    """Give a request the ID that its app left to the radio."""
    message = mesh_pb2.ToRadio.FromString(payload)
    message.packet.id = packet_id
    return message.SerializeToString()
