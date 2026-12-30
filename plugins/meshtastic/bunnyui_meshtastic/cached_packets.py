"""One rule for the packets that the pinned firmware rebuilds from its node database."""

from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2, telemetry_pb2

_MULTIPLIER = 2654435761
_TELEMETRY = {
    name: telemetry_pb2.Telemetry.DESCRIPTOR.fields_by_name[name].number
    for name in ("device_metrics", "environment_metrics")
}
CACHED_KINDS = (
    (portnums_pb2.POSITION_APP, portnums_pb2.POSITION_APP),
    (portnums_pb2.NODE_STATUS_APP, portnums_pb2.NODE_STATUS_APP),
    *((portnums_pb2.TELEMETRY_APP, kind) for kind in _TELEMETRY.values()),
)


def state_kind(data: mesh_pb2.Data) -> int | None:
    """Name the kind of stored state in one payload. Unreadable telemetry raises `DecodeError`."""
    if data.portnum in {portnums_pb2.POSITION_APP, portnums_pb2.NODE_STATUS_APP}:
        return data.portnum
    if data.portnum == portnums_pb2.TELEMETRY_APP:
        telemetry = telemetry_pb2.Telemetry.FromString(data.payload)
        return _TELEMETRY.get(telemetry.WhichOneof("variant") or "")
    return None


def cached_packet_id(sender: int, received: int, kind: int) -> int:
    """Derive the ID that the firmware gives to a rebuilt packet."""
    value = (sender * _MULTIPLIER + received) & 0xFFFFFFFF
    return ((value * _MULTIPLIER + kind) & 0xFFFFFFFF) or 1


def cached_packet_kind(packet: mesh_pb2.MeshPacket) -> int | None:
    """Name the kind of a packet that the pinned firmware rebuilt from its node database.

    The firmware sends these after each configuration, with an ID that it derives from the
    sender, the receive time, and the kind. They are old state, not new traffic. Unreadable
    telemetry raises `DecodeError`.
    """
    if packet.WhichOneof("payload_variant") != "decoded":
        return None
    kind = state_kind(packet.decoded)
    if kind is None or not packet.HasField("rx_time"):
        return None
    expected = cached_packet_id(getattr(packet, "from"), packet.rx_time, kind)
    return kind if packet.id == expected else None
