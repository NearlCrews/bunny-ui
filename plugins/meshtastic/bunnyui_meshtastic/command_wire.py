"""Bounded diagnostic PhoneAPI frames and correlation facts, without connection ownership."""

from datetime import datetime

from bunnyui.domain.command_routing import MESSAGES, CommandError, Operation
from bunnyui.domain.commands import (
    Command,
    CommandAnswer,
    CommandEvidence,
    CommandState,
    EvidenceKind,
)
from bunnyui.domain.ingestion import MeshObservation
from google.protobuf.message import DecodeError

from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2, telemetry_pb2

MAX_COMMAND_FRAME = 512
_PORTS = {
    Operation.TRACEROUTE: portnums_pb2.TRACEROUTE_APP,
    Operation.REQUEST_NODE_INFO: portnums_pb2.NODEINFO_APP,
    Operation.REQUEST_POSITION: portnums_pb2.POSITION_APP,
    Operation.REQUEST_TELEMETRY: portnums_pb2.TELEMETRY_APP,
    Operation.REQUEST_NEIGHBOR_INFO: portnums_pb2.NEIGHBORINFO_APP,
    Operation.CHANNEL_TAPBACK: portnums_pb2.TEXT_MESSAGE_APP,
    Operation.CHANNEL_REPLY: portnums_pb2.TEXT_MESSAGE_APP,
    Operation.CHANNEL_TEXT: portnums_pb2.TEXT_MESSAGE_APP,
    Operation.DIRECT_TEXT: portnums_pb2.TEXT_MESSAGE_APP,
}


def radio_generated(packet: mesh_pb2.MeshPacket) -> bool:
    """Only local packets can speak for the connected radio about its own settings."""
    return (
        packet.transport_mechanism == mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
        and not packet.via_mqtt
        and not packet.HasField("rx_rssi")
    )


def encode_command(command: Command) -> bytes:
    """Encode an already committed dispatch. The owning source writes these bytes once."""
    sent, request = command.dispatch, command.request
    if sent is None or command.state is not CommandState.DISPATCHED:
        raise CommandError("command_not_dispatched", 409)
    data = mesh_pb2.Data(portnum=_PORTS[request.operation])
    if request.operation in MESSAGES:
        if request.message is None or request.message.text is None:
            raise CommandError("message_text_unavailable", 409)
        data.payload = request.message.text.encode()
        if request.message.reply_to is not None:
            data.reply_id = request.message.reply_to
        if request.operation is Operation.CHANNEL_TAPBACK or request.message.tapback:
            data.emoji = 1
    else:
        data.want_response = True
    if request.operation is Operation.REQUEST_TELEMETRY:
        # An empty variant names the measurements that the target should return.
        wanted = telemetry_pb2.Telemetry()
        getattr(wanted, request.telemetry.value).SetInParent()
        data.payload = wanted.SerializeToString()
    client = request.client
    packet = mesh_pb2.MeshPacket(
        id=sent.packet_id,
        to=int(request.target.native_id[1:], 16),
        channel=request.channel_index,
        hop_limit=sent.hop_limit,
        # A radio repeats an unanswered broadcast up to three times when it wants an
        # acknowledgment, and a channel message has no single node that could send one.
        want_ack=client.want_ack if client is not None else not request.target.broadcast,
    )
    key = client.target_key if client is not None else None
    if client is None and request.message is not None:
        key = request.message.target_key
    if key is not None or (client is not None and client.pki_encrypted):
        packet.pki_encrypted = True
    if key is not None:
        # The radio compares this key with its own record, and refuses a mismatch.
        packet.public_key = bytes.fromhex(key)
    setattr(packet, "from", int(request.radio.physical_id[1:], 16))
    packet.decoded.CopyFrom(data)
    return encode_packet(packet)


def encode_packet(packet: mesh_pb2.MeshPacket) -> bytes:
    """Check the full PhoneAPI payload before it enters the transport."""
    result = mesh_pb2.ToRadio(packet=packet).SerializeToString()
    if len(result) > MAX_COMMAND_FRAME:
        raise CommandError("command_frame_limit")
    return result


def correlated_packet(raw: bytes) -> mesh_pb2.MeshPacket | None:
    """Return a decoded packet that names a request and two nodes. This proves no sender."""
    if not 0 < len(raw) <= MAX_COMMAND_FRAME:
        return None
    try:
        frame = mesh_pb2.FromRadio.FromString(raw)
    except DecodeError:
        return None
    if frame.WhichOneof("payload_variant") != "packet":
        return None
    packet = frame.packet
    if packet.WhichOneof("payload_variant") != "decoded" or not packet.decoded.request_id:
        return None
    if {getattr(packet, "from"), packet.to} & {0, 0xFFFFFFFF}:
        return None
    return packet


def _answer(sample: MeshObservation) -> CommandAnswer | None:
    """Keep what the reply said. A route has its own report."""
    if sample.packet_type == "traceroute":
        return None
    claim = sample.node_claim
    return CommandAnswer(
        name=(claim.name or claim.short_name) if claim is not None else None,
        has_position=sample.position is not None,
        telemetry=sample.telemetry,
        neighbors=sample.neighbors.neighbors if sample.neighbors is not None else (),
    )


def command_evidence(
    raw: bytes,
    observations: tuple[MeshObservation, ...],
    *,
    source_id: str,
    generation: int,
    network_id: str,
    physical_id: str,
    received_at: datetime,
    session_verified: bool,
) -> CommandEvidence | None:
    """Retain response metadata and what was answered.

    Cached RF records cannot become diagnostic replies.

    Local routing reports can lack reception metrics. Their request ID and self origin
    are retained as local evidence, never promoted to a remote diagnostic response.
    """
    packet = correlated_packet(raw) if session_verified else None
    if packet is None:
        return None
    origin, destination = getattr(packet, "from"), packet.to
    sample = next(
        (
            item
            for item in observations
            if (
                item.packet_id == packet.id
                and item.native_sender == origin
                and item.native_destination == destination
                and item.ingest_class == "live"
                and item.decode_state in {"decoded_by_radio", "decrypted_by_hoptrellis"}
            )
        ),
        None,
    )
    local_routing = (
        packet.decoded.portnum == portnums_pb2.ROUTING_APP
        and f"!{origin:08x}" == physical_id == f"!{destination:08x}"
    )
    if sample is None and not local_routing:
        return None
    kind, error = EvidenceKind.REPLY, None
    if packet.decoded.portnum == portnums_pb2.ROUTING_APP:
        try:
            routing = mesh_pb2.Routing.FromString(packet.decoded.payload)
        except DecodeError:
            return None
        if routing.WhichOneof("variant") != "error_reason":
            return None
        if routing.error_reason == mesh_pb2.Routing.NONE:
            kind = EvidenceKind.ROUTING_ACK
        else:
            kind = EvidenceKind.ROUTING_ERROR
            try:
                error = mesh_pb2.Routing.Error.Name(routing.error_reason).lower()
            except ValueError:
                return None
    try:
        return CommandEvidence(
            kind=kind,
            source_id=source_id,
            generation=generation,
            network_id=network_id,
            request_packet_id=packet.decoded.request_id,
            origin_id=f"!{origin:08x}",
            destination_id=f"!{destination:08x}",
            observed_at=received_at,
            ingest_class="live",
            via_mqtt=packet.via_mqtt,
            packet_type=sample.packet_type
            if sample is not None and kind is EvidenceKind.REPLY
            else None,
            payload_decoded=sample is not None and kind is EvidenceKind.REPLY,
            error_code=error,
            authenticity=sample.authenticity if sample is not None else "unverified",
            traceroute=sample.traceroute
            if sample is not None and kind is EvidenceKind.REPLY
            else None,
            answer=_answer(sample) if sample is not None and kind is EvidenceKind.REPLY else None,
        )
    except CommandError, ValueError:
        return None
