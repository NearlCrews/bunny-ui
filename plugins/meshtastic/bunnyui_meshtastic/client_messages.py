"""The messages that BunnyUI itself writes to a connected app, in the radio's own format."""

from datetime import datetime

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2

WARNING_LEVEL = mesh_pb2.LogRecord.WARNING
INFO_LEVEL = mesh_pb2.LogRecord.INFO
_MAX_NOTICE_BYTES = 200


def queue_status(free: int, maxlen: int, packet_id: int = 0) -> bytes:
    """Answer a heartbeat, or tell an app that the radio took its packet."""
    return mesh_pb2.FromRadio(
        queueStatus=mesh_pb2.QueueStatus(free=free, maxlen=maxlen, mesh_packet_id=packet_id)
    ).SerializeToString()


def notice(text: str, at: datetime, *, warning: bool = True, reply_to: int | None = None) -> bytes:
    """Show one sentence in the app. Both pinned apps display it to the person."""
    value = mesh_pb2.ClientNotification(
        level=WARNING_LEVEL if warning else INFO_LEVEL,
        time=int(at.timestamp()),
        message=text.encode()[:_MAX_NOTICE_BYTES].decode(errors="ignore"),
    )
    if reply_to is not None:
        value.reply_id = reply_to
    return mesh_pb2.FromRadio(clientNotification=value).SerializeToString()


def _local_answer(own_node: int, answer_id: int, request_id: int) -> mesh_pb2.FromRadio:
    result = mesh_pb2.FromRadio()
    packet = result.packet
    setattr(packet, "from", own_node)
    packet.to, packet.id = own_node, answer_id
    packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
    packet.decoded.request_id = request_id
    return result


def routing_result(own_node: int, answer_id: int, request_id: int, error: int) -> bytes:
    """End one request of an app locally. This is never evidence of a transmission."""
    result = _local_answer(own_node, answer_id, request_id)
    result.packet.decoded.portnum = portnums_pb2.ROUTING_APP
    routing = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.Error.Name(error))
    result.packet.decoded.payload = routing.SerializeToString()
    return result.SerializeToString()


def admin_result(
    own_node: int, answer_id: int, request_id: int, message: admin_pb2.AdminMessage
) -> bytes:
    result = _local_answer(own_node, answer_id, request_id)
    result.packet.decoded.portnum = portnums_pb2.ADMIN_APP
    result.packet.decoded.payload = message.SerializeToString()
    return result.SerializeToString()


def forwarded(message: mesh_pb2.FromRadio) -> bytes | None:
    """Return what apps may see of one message from the radio, or None for the rest.

    An administration answer can carry any setting of the radio, so none is passed on.
    """
    kind = message.WhichOneof("payload_variant")
    if kind == "queueStatus":
        return message.SerializeToString()
    if kind == "clientNotification":
        source = message.clientNotification
        shown = mesh_pb2.ClientNotification(
            level=source.level, time=source.time, message=source.message
        )
        if source.HasField("reply_id"):
            shown.reply_id = source.reply_id
        return mesh_pb2.FromRadio(clientNotification=shown).SerializeToString()
    if kind == "packet" and message.packet.decoded.portnum != portnums_pb2.ADMIN_APP:
        return message.SerializeToString()
    return None


def sent_message(payload: bytes, own_node: int, at: datetime) -> bytes:
    """Show a message that BunnyUI just sent, as a packet from the radio's own node."""
    result = mesh_pb2.FromRadio(packet=mesh_pb2.ToRadio.FromString(payload).packet)
    setattr(result.packet, "from", own_node)
    # Toward the radio this is the key of the recipient. An app reads it as the key of the
    # sender, and would report a key mismatch for the person's own radio.
    result.packet.ClearField("public_key")
    result.packet.rx_time = int(at.timestamp())
    result.packet.hop_start = result.packet.hop_limit
    result.packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
    return result.SerializeToString()
