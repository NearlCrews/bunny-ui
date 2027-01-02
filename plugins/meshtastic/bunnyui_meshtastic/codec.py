"""Pure bounded Meshtastic packet decoding shared by direct and MQTT adapters."""

import hashlib
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from bunnyui.domain.ingestion import ChannelKey, DecodeResult, MeshObservation, ReceivedMessage
from google.protobuf.message import DecodeError

from bunnyui_meshtastic.channel import (
    ChannelDecodeError,
    channel_hash,
    decrypt,
    decrypt_configured,
)
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from bunnyui_meshtastic.metadata import InvalidMetadata, Metadata, parse_metadata
from bunnyui_meshtastic.ports import admissible_port

MAX_ENCRYPTED = 256
MAX_MESSAGE_BYTES = 240


def _reported_time(
    packet: mesh_pb2.MeshPacket, received_at: datetime
) -> tuple[datetime | None, str]:
    if not packet.HasField("rx_time"):
        return None, "absent"
    reported_at = datetime.fromtimestamp(packet.rx_time, UTC)
    if reported_at < datetime(2020, 1, 1, tzinfo=UTC):
        return reported_at, "before_2020"
    if reported_at > received_at + timedelta(minutes=5):
        return reported_at, "future"
    return reported_at, "plausible"


def _packet_type(port: int | None) -> str:
    if port is None:
        return "encrypted"
    try:
        return portnums_pb2.PortNum.Name(port).removesuffix("_APP").lower()
    except ValueError:
        return "unknown_port"


def _metadata(data: mesh_pb2.Data, sender: int | None, via_mqtt: bool) -> Metadata:
    """Parse one packet on an admissible port, failing only with a finite reason code."""
    if not admissible_port(data.portnum):
        raise InvalidMetadata("unsupported_port")
    try:
        return parse_metadata(data, sender, via_mqtt)
    except InvalidMetadata:
        raise
    except (DecodeError, ValueError, OverflowError) as error:
        raise InvalidMetadata("invalid_metadata_payload") from error


def _message(
    packet: mesh_pb2.MeshPacket, data: mesh_pb2.Data | None, *, decoded_by_radio: bool
) -> ReceivedMessage | None:
    """Read the content of a text packet. Admission decides what happens to it."""
    if (
        data is None
        or data.portnum != portnums_pb2.TEXT_MESSAGE_APP
        or not 0 < len(data.payload) <= MAX_MESSAGE_BYTES
    ):
        return None
    try:
        text = data.payload.decode()
    except UnicodeDecodeError:
        return None
    # PostgreSQL cannot store this character.
    if "\0" in text:
        return None
    # For a packet that a radio decoded, this field is the index of its channel.
    local = decoded_by_radio and packet.WhichOneof("payload_variant") == "decoded"
    return ReceivedMessage(
        packet.channel if local and packet.channel <= 7 else None,
        text,
        direct=packet.to != 0xFFFFFFFF,
        reply_to=data.reply_id or None,
        tapback=bool(data.emoji),
        verified=local and packet.pki_encrypted,
    )


def _decrypted_data(plaintext: bytes) -> mesh_pb2.Data | None:
    """Return decrypted bytes only when they form a packet on an admissible port."""
    try:
        data = mesh_pb2.Data.FromString(plaintext)
    except DecodeError:
        return None
    return data if admissible_port(data.portnum) else None


def decode_packet(
    packet: mesh_pb2.MeshPacket,
    received_at: datetime,
    *,
    receiver_id: int,
    channel: str | None,
    keys: tuple[ChannelKey, ...] = (),
    ingest_class: str = "live",
    decoded_by_radio: bool = False,
    extra_notes: tuple[str, ...] = (),
    map_topic: bool | None = None,
) -> DecodeResult:
    """Normalize one packet, including optional text for the message admission policy."""
    if received_at.tzinfo is None or received_at.utcoffset() != timedelta(0):
        return DecodeResult(None, "invalid_receive_time")
    if packet.hop_start > 7 or packet.hop_limit > 7 or packet.channel > 255:
        return DecodeResult(None, "invalid_packet_header")
    if not math.isfinite(packet.rx_snr):
        return DecodeResult(None, "invalid_packet_signal")
    if packet.WhichOneof("payload_variant") is None:
        return DecodeResult(None, "missing_packet_payload")
    sender = getattr(packet, "from") or None
    ciphertext = packet.encrypted if packet.WhichOneof("payload_variant") == "encrypted" else None
    if ciphertext is not None and not 0 < len(ciphertext) <= MAX_ENCRYPTED:
        return DecodeResult(None, "encrypted_size_limit")
    metadata = Metadata()
    notes = [*extra_notes, "snr_presence_implicit"]
    data: mesh_pb2.Data | None = None
    key_id: str | None = None
    reason: str | None = None
    if ciphertext is None:
        state, authenticity = (
            ("decoded_by_radio", "plaintext")
            if decoded_by_radio
            else ("decoded_by_gateway", "broker_reported")
        )
        data = packet.decoded
        try:
            metadata = _metadata(data, sender, packet.via_mqtt)
        except InvalidMetadata as error:
            state, reason = "decoding_failed", str(error)
    else:
        state = "encrypted_no_matching_key"
        # A radio that could not read a packet reports nothing about who sent it.
        authenticity = "unverified" if decoded_by_radio else "broker_reported"
        if packet.pki_encrypted or channel == "PKI":
            state = "encrypted_to_other_node"
            notes.append("pki_payload_not_attempted")
        elif sender is None:
            state, reason = "decoding_failed", "encrypted_sender_absent"
        else:
            try:
                plaintext, candidate_key_id, _mode = decrypt_configured(
                    ciphertext,
                    sender=sender,
                    destination=packet.to,
                    packet_id=packet.id,
                    channel=channel or "",
                    hash_value=packet.channel,
                    keys=keys,
                )
                if plaintext is not None:
                    candidate = _decrypted_data(plaintext)
                    if candidate is None:
                        # A key that shares the channel hash can yield arbitrary bytes.
                        # The packet stays opaque and keeps its ciphertext.
                        reason = "invalid_decrypted_data"
                    else:
                        metadata = _metadata(candidate, sender, packet.via_mqtt)
                        data, key_id = candidate, candidate_key_id
                        state, authenticity = "decrypted_by_hoptrellis", "channel_encrypted"
            except (ChannelDecodeError, InvalidMetadata) as error:
                # Invalid metadata inside a well-formed packet also ends here. A configured
                # key might open that body, so it is not an opaque packet without a key.
                state, reason = "decoding_failed", str(error)
    if map_topic is True and not metadata.is_map_report:
        return DecodeResult(None, "map_topic_payload_mismatch")
    if map_topic is False and metadata.is_map_report:
        return DecodeResult(None, "map_topic_payload_mismatch")
    if reason:
        notes.append(reason)
    notes.extend(metadata.notes)
    fingerprint_bytes = data.payload if data is not None else ciphertext or b""
    fingerprint_kind = "decoded_payload" if data is not None else "ciphertext"
    port = int(data.portnum) if data is not None else None
    ingest = "map_report" if ingest_class == "live" and metadata.is_map_report else ingest_class
    reported_at, time_state = _reported_time(packet, received_at)
    return DecodeResult(
        MeshObservation(
            received_at=received_at,
            native_sender=sender,
            native_destination=packet.to or None,
            packet_id=packet.id,
            gateway_id=receiver_id,
            channel=channel,
            packet_type=_packet_type(port),
            port=port,
            decode_state=state,
            authenticity=authenticity,
            ingest_class=ingest,
            via_mqtt=packet.via_mqtt,
            hop_start=packet.hop_start,
            hop_limit=packet.hop_limit,
            rssi_dbm=float(packet.rx_rssi) if packet.HasField("rx_rssi") else None,
            # A 0 counts only beside a signal strength. Without one, nothing was measured.
            snr_db=packet.rx_snr if packet.rx_snr or packet.HasField("rx_rssi") else None,
            fingerprint=hashlib.sha256(fingerprint_bytes).hexdigest(),
            fingerprint_kind=fingerprint_kind,
            ciphertext=(
                ciphertext
                if state in {"encrypted_no_matching_key", "encrypted_to_other_node"}
                else None
            ),
            node_claim=metadata.node_claim,
            position=metadata.position,
            neighbors=metadata.neighbors,
            telemetry=metadata.telemetry,
            traceroute=metadata.traceroute,
            is_map_report=metadata.is_map_report,
            notes=tuple(notes),
            key_id=key_id,
            reported_at=reported_at,
            reported_time_state=time_state,
            payload_bytes=len(data.payload) if data is not None else len(ciphertext or b""),
            channel_hash=packet.channel if state == "encrypted_no_matching_key" else None,
            message=_message(packet, data, decoded_by_radio=decoded_by_radio),
        ),
        reason,
    )


def decode_stored(seen: MeshObservation, key: ChannelKey) -> MeshObservation | None:
    """Decode one packet that was stored without a matching key, or return none.

    AES-CTR accepts every key, and the hash of a channel has only 256 values. The result
    therefore counts only when the bytes are exactly what a radio would have encoded.
    """
    if (
        seen.decode_state != "encrypted_no_matching_key"
        or seen.ciphertext is None
        or seen.native_sender is None
        or (seen.channel is None and seen.channel_hash is None)
        or seen.channel not in {None, key.name}
        or seen.channel_hash not in {None, channel_hash(key)}
    ):
        return None
    try:
        plaintext = decrypt(
            key,
            seen.ciphertext,
            sender=seen.native_sender,
            destination=seen.native_destination or 0,
            packet_id=seen.packet_id,
        )
        data = _decrypted_data(plaintext)
        if data is None or data.SerializeToString(deterministic=True) != plaintext:
            return None
        _metadata(data, seen.native_sender, seen.via_mqtt)
    except ChannelDecodeError, InvalidMetadata:
        return None
    destination = seen.native_destination or 0
    message = _message(mesh_pb2.MeshPacket(to=destination), data, decoded_by_radio=False)
    if message is None and data.portnum == portnums_pb2.TEXT_MESSAGE_APP:
        return None
    return replace(
        seen,
        channel=key.name,
        packet_type=_packet_type(data.portnum),
        port=data.portnum,
        decode_state="decrypted_by_hoptrellis",
        authenticity="channel_encrypted",
        fingerprint=hashlib.sha256(data.payload).hexdigest(),
        fingerprint_kind="decoded_payload",
        ciphertext=None,
        channel_hash=None,
        key_id=key.id,
        payload_bytes=len(data.payload),
        message=message,
    )
