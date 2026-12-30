"""Bounded, pure MQTT ServiceEnvelope decoding for observation and message admission."""

import math
import re
from datetime import timedelta

from bunnyui.domain.ingestion import BrokerMessage, ChannelKey, DecodeResult
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.generated.meshtastic import mqtt_pb2
from google.protobuf.message import DecodeError

MAX_ENVELOPE = 4096
_ID = re.compile(r"![0-9a-fA-F]{8}")


class InvalidEnvelope(ValueError):
    pass


def _gateway(value: str) -> int:
    if not _ID.fullmatch(value):
        raise InvalidEnvelope("invalid_gateway")
    native_id = int(value[1:], 16)
    if native_id in {0, 0xFFFFFFFF}:
        raise InvalidEnvelope("invalid_gateway")
    return native_id


def _topic(topic: str, envelope: mqtt_pb2.ServiceEnvelope) -> bool:
    if not 1 <= len(topic.encode("utf-8")) <= 512 or any(
        char in topic for char in ("\x00", "+", "#")
    ):
        raise InvalidEnvelope("invalid_topic")
    if not 1 <= len(envelope.channel_id.encode("utf-8")) <= 32 or any(
        ord(char) < 32 or ord(char) == 127 or char in "/+#" for char in envelope.channel_id
    ):
        raise InvalidEnvelope("invalid_channel_name")
    parts = topic.split("/")
    if len(parts) >= 4 and parts[-3:] == ["2", "map", ""]:
        if not all(parts[:-3]):
            raise InvalidEnvelope("invalid_topic")
        return True
    if len(parts) < 5 or parts[-4:-2] != ["2", "e"] or not all(parts[:-4]):
        raise InvalidEnvelope("unsupported_topic")
    if parts[-2] != envelope.channel_id or _gateway(parts[-1]) != _gateway(envelope.gateway_id):
        raise InvalidEnvelope("topic_envelope_mismatch")
    return False


def _validate(message: BrokerMessage, envelope: mqtt_pb2.ServiceEnvelope) -> bool:
    if message.received_at.tzinfo is None or message.received_at.utcoffset() != timedelta(0):
        raise InvalidEnvelope("invalid_receive_time")
    if not envelope.HasField("packet"):
        raise InvalidEnvelope("missing_packet")
    _gateway(envelope.gateway_id)
    is_map = _topic(message.topic, envelope)
    packet = envelope.packet
    if packet.hop_start > 7 or packet.hop_limit > 7 or packet.channel > 255:
        raise InvalidEnvelope("invalid_packet_header")
    if not math.isfinite(packet.rx_snr):
        raise InvalidEnvelope("invalid_packet_signal")
    if packet.WhichOneof("payload_variant") is None:
        raise InvalidEnvelope("missing_packet_payload")
    return is_map


def decode(message: BrokerMessage, keys: tuple[ChannelKey, ...] = ()) -> DecodeResult:
    """Decode only supplied bytes and explicitly configured keys, without I/O or state."""
    if not 0 < len(message.payload) <= MAX_ENVELOPE:
        return DecodeResult(None, "envelope_size_limit")
    try:
        envelope = mqtt_pb2.ServiceEnvelope.FromString(message.payload)
        topic_is_map = _validate(message, envelope)
    except (DecodeError, InvalidEnvelope, UnicodeError) as error:
        return DecodeResult(
            None, str(error) if isinstance(error, InvalidEnvelope) else "malformed_envelope"
        )
    return decode_packet(
        envelope.packet,
        message.received_at,
        receiver_id=_gateway(envelope.gateway_id),
        channel=envelope.channel_id,
        keys=keys,
        ingest_class="retained" if message.retained else "live",
        extra_notes=("mqtt_gateway_claim_unverified",)
        + (("broker_retained_delivery",) if message.retained else ()),
        map_topic=topic_is_map,
    )
