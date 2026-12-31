"""Strict bounded normalization around the MeshCore SDK's format parsers.

Every length, version, and path limit is checked before the SDK sees a frame. The
SDK's own packet hash covers only the payload, so it is never used for identity.
Results carry normalized metadata only: no bodies, raw frames, or signatures.
"""

import hashlib
import json
import logging
import re
from collections.abc import Container
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast

from bunnyui.domain.ingestion import (
    DecodeResult,
    MeshObservation,
    PositionSample,
    PublicKeyClaim,
    TelemetryValue,
)
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from meshcore.events import Event, EventDispatcher, EventType
from meshcore.meshcore_parser import MeshcorePacketParser
from meshcore.reader import MessageReader

MAX_PATH_BYTES = 64
MAX_PACKET_PAYLOAD = 184
MAX_PACKET = 1 + 4 + 1 + MAX_PATH_BYTES + MAX_PACKET_PAYLOAD
MAX_NAME_BYTES = 32

SELF_INFO_BYTES = 58
DEVICE_INFO_BYTES = 82
BOARD_BYTES = slice(20, 60)
CONTACT_BYTES = 148
# Protocol 10 introduced the 82-byte DEVICE_INFO layout. The release string, not
# this number, sets the supported range, because the two change independently.
MIN_COMPANION_PROTOCOL = 10

ROUTE_TRANSPORT_FLOOD, ROUTE_FLOOD, ROUTE_DIRECT, ROUTE_TRANSPORT_DIRECT = range(4)
PAYLOAD_ADVERT = 4
PAYLOAD_TRACE = 9
PACKET_TYPES = {
    0: "req",
    1: "response",
    2: "txt_msg",
    3: "ack",
    4: "advert",
    5: "grp_txt",
    6: "grp_data",
    7: "anon_req",
    8: "path",
    9: "trace",
    10: "multipart",
    11: "control",
    15: "raw_custom",
}
_OPAQUE_TYPES = frozenset({0, 1, 2, 5, 6, 7, 8, 15})
_ROLES = {1: "companion", 2: "repeater", 3: "room_server", 4: "sensor"}
_RELEASE = re.compile(r"v?1\.(?:18|19)\.\d{1,3}(?:[-+.][0-9A-Za-z.+-]{1,32})?")
_KEY = re.compile(r"[0-9a-f]{64}")

# An advert is a public key, a timestamp, a signature, and application data.
_ADVERT_KEY_END = 32
_ADVERT_TIME_END = _ADVERT_KEY_END + 4
_ADVERT_SIGNATURE_END = _ADVERT_TIME_END + 64
# The firmware's MAX_ADVERT_DATA_SIZE. It never creates a longer advert.
MAX_ADVERT_DATA_BYTES = 32
# Application data starts with one flags byte, which precedes the optional fields.
_ADVERT_FIXED_BYTES = _ADVERT_SIGNATURE_END + 1
_ADVERT_FIELDS = ((0x10, 8), (0x20, 2), (0x40, 2))


class CodecError(ValueError):
    """Finite local-frame failure without radio fields or raw bytes."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class _RejectSdkRecords(logging.Filter):
    """The SDK writes raw frames, keys, and names to its logger at debug level."""

    def filter(self, record: logging.LogRecord) -> bool:
        del record
        return False


logging.getLogger("meshcore").addFilter(_RejectSdkRecords())


class _PacketParser(Protocol):
    keep_channel_secrets: bool

    async def parsePacketPayload(
        self, payload: bytes, log_data: dict[str, object]
    ) -> dict[str, object]: ...


class _FrameReader(Protocol):
    keep_channel_secrets: bool

    async def handle_rx(self, data: bytearray) -> None: ...


class _EventCollector(EventDispatcher):
    """Return parsed events to the caller without the SDK's queue or tasks."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[Event] = []

    async def dispatch(self, event: Event) -> None:
        self.events.append(event)


@dataclass(frozen=True)
class SelfInfo:
    public_key: str
    name: str | None
    role: str | None
    position: PositionSample | None


@dataclass(frozen=True)
class DeviceInfo:
    firmware: str
    protocol: int
    board: str | None = None


@dataclass(frozen=True)
class Contact:
    public_key: str
    name: str | None
    role: str | None
    position: PositionSample | None
    advert_time: int
    transient: bool


def supported_release(version: str) -> bool:
    """Accept only MeshCore 1.18 and 1.19 releases, with an optional build suffix."""
    return _RELEASE.fullmatch(version) is not None


def full_public_key(value: str) -> str | None:
    """Return a canonical full key. Prefixes and the zero key are not identities."""
    key = value.lower()
    return key if _KEY.fullmatch(key) and int(key, 16) else None


def display_name(value: object) -> str | None:
    """Return a bounded name. An unusable name must not hide the identity."""
    if not isinstance(value, str):
        return None
    name = value.strip("\0 ")
    if len(name.encode()) > MAX_NAME_BYTES or any(
        ord(char) < 32 or 127 <= ord(char) < 160 for char in name
    ):
        return None
    return name or None


def board_name(raw: bytes) -> str | None:
    """Return the manufacturer text that names a board, as far as it is plain ASCII."""
    name = raw.decode("ascii", "replace").strip()
    return name if 0 < len(name) <= 40 and name.isascii() and name.isprintable() else None


def _position(latitude: object, longitude: object, origin: str) -> PositionSample | None:
    if not isinstance(latitude, float) or not isinstance(longitude, float):
        return None
    if latitude == longitude == 0.0 or not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return PositionSample(latitude, longitude, origin=origin)


def _role(value: object) -> str | None:
    return _ROLES.get(value) if isinstance(value, int) else None


def _claimed_time(seconds: object, received_at: datetime) -> tuple[datetime | None, str]:
    if not isinstance(seconds, int) or seconds <= 0:
        return None, "absent"
    reported_at = datetime.fromtimestamp(seconds, UTC)
    if reported_at < datetime(2020, 1, 1, tzinfo=UTC):
        return reported_at, "before_2020"
    if reported_at > received_at + timedelta(minutes=5):
        return reported_at, "future"
    return reported_at, "plausible"


async def _sdk_fields(frame: bytes, expected: EventType) -> dict[str, object] | None:
    """Parse one validated frame with a fresh reader, so the SDK retains nothing."""
    collector = _EventCollector()
    reader = cast(_FrameReader, MessageReader(collector))
    reader.keep_channel_secrets = False
    await reader.handle_rx(bytearray(frame))
    if len(collector.events) != 1 or collector.events[0].type is not expected:
        return None
    return cast(dict[str, object], collector.events[0].payload)


async def parse_self_info(frame: bytes) -> SelfInfo:
    if not SELF_INFO_BYTES <= len(frame) <= SELF_INFO_BYTES + MAX_NAME_BYTES:
        raise CodecError("malformed_self_info")
    fields = await _sdk_fields(frame, EventType.SELF_INFO)
    key = full_public_key(str(fields.get("public_key"))) if fields is not None else None
    if fields is None or key is None:
        raise CodecError("malformed_self_info")
    return SelfInfo(
        key,
        display_name(fields.get("name")),
        _role(fields.get("adv_type")),
        _position(fields.get("adv_lat"), fields.get("adv_lon"), "local_report"),
    )


async def parse_device_info(frame: bytes) -> DeviceInfo:
    if len(frame) < 2:
        raise CodecError("malformed_device_info")
    if frame[1] < MIN_COMPANION_PROTOCOL:
        raise CodecError("unsupported_firmware")
    if len(frame) < DEVICE_INFO_BYTES:
        raise CodecError("malformed_device_info")
    # Bytes 4 through 7 hold the Bluetooth PIN. Clear it before any parsing.
    redacted = frame[:4] + bytes(4) + frame[8:DEVICE_INFO_BYTES]
    fields = await _sdk_fields(redacted, EventType.DEVICE_INFO)
    if fields is None:
        raise CodecError("malformed_device_info")
    version = fields.get("ver")
    if not isinstance(version, str) or not supported_release(version):
        raise CodecError("unsupported_firmware")
    return DeviceInfo(version, frame[1], board_name(frame[BOARD_BYTES].partition(b"\0")[0]))


async def parse_contact(frame: bytes, expected: EventType) -> Contact:
    """Parse a saved contact or a new-advert push, which share one fixed layout."""
    if len(frame) != CONTACT_BYTES:
        raise CodecError("malformed_contact")
    fields = await _sdk_fields(frame, expected)
    key = full_public_key(str(fields.get("public_key"))) if fields is not None else None
    if fields is None or key is None:
        raise CodecError("malformed_contact")
    advert_time = fields.get("last_advert")
    return Contact(
        key,
        display_name(fields.get("adv_name")),
        _role(fields.get("type")),
        _position(fields.get("adv_lat"), fields.get("adv_lon"), "device_cache"),
        advert_time if isinstance(advert_time, int) else 0,
        transient=fields.get("type") == 0,
    )


def _path_offset(header: int) -> int:
    has_transport_codes = header & 0x03 in {ROUTE_TRANSPORT_FLOOD, ROUTE_TRANSPORT_DIRECT}
    return 5 if has_transport_codes else 1


def _packet_error(raw: bytes) -> str | None:
    """Apply the documented version 1 limits before the SDK reads the packet."""
    if not raw:
        return "packet_truncated"
    if len(raw) > MAX_PACKET:
        return "packet_size_limit"
    if raw[0] >> 6:
        return "unsupported_packet_version"
    offset = _path_offset(raw[0])
    if len(raw) <= offset:
        return "packet_truncated"
    hash_size = (raw[offset] >> 6) + 1
    if hash_size > 3:
        return "unsupported_path_encoding"
    path_bytes = hash_size * (raw[offset] & 0x3F)
    if path_bytes > MAX_PATH_BYTES:
        return "path_size_limit"
    payload_bytes = len(raw) - offset - 1 - path_bytes
    if payload_bytes < 1:
        return "packet_truncated"
    if payload_bytes > MAX_PACKET_PAYLOAD:
        return "payload_size_limit"
    return None


def packet_fingerprint(payload_type: int, encoded_path_length: int, payload: bytes) -> str:
    """Digest the fields that every copy of one packet shares.

    Relays change the path, so it is excluded. A trace is the exception: it can
    revisit a node with the same payload, and only its path length then differs.
    """
    identity = bytes([payload_type])
    if payload_type == PAYLOAD_TRACE:
        identity += bytes([encoded_path_length])
    return hashlib.sha256(identity + payload).hexdigest()


def _advert_is_complete(payload: bytes) -> bool:
    if len(payload) < _ADVERT_FIXED_BYTES:
        return False
    flags = payload[_ADVERT_FIXED_BYTES - 1]
    optional = sum(size for flag, size in _ADVERT_FIELDS if flags & flag)
    return len(payload) >= _ADVERT_FIXED_BYTES + optional


def verify_advertisement_signature(payload: bytes) -> bool:
    """Check that an advert's own key signed its key, timestamp, and application data.

    The SDK parses the signature without checking it. A valid signature establishes
    who created the content, never which radio transmitted the copy that was heard.
    """
    if (
        not _advert_is_complete(payload)
        or len(payload) > _ADVERT_SIGNATURE_END + MAX_ADVERT_DATA_BYTES
    ):
        return False
    signature = payload[_ADVERT_TIME_END:_ADVERT_SIGNATURE_END]
    message = payload[:_ADVERT_TIME_END] + payload[_ADVERT_SIGNATURE_END:]
    try:
        Ed25519PublicKey.from_public_bytes(payload[:_ADVERT_KEY_END]).verify(signature, message)
    except InvalidSignature, ValueError:
        return False
    return True


@dataclass(frozen=True)
class _Advert:
    claim: PublicKeyClaim
    position: PositionSample | None
    timestamp: object
    verified: bool


def _advert(fields: dict[str, object], payload: bytes) -> _Advert | None:
    key = full_public_key(str(fields.get("adv_key")))
    if key is None or not _advert_is_complete(payload):
        return None
    return _Advert(
        PublicKeyClaim(
            public_key=key,
            name=display_name(fields.get("adv_name")),
            role=_role(fields.get("adv_type")),
        ),
        _position(fields.get("adv_lat"), fields.get("adv_lon"), "position_packet"),
        fields.get("adv_timestamp"),
        # The signature covers the payload's key, so the SDK must report that same key.
        payload[:_ADVERT_KEY_END].hex() == key and verify_advertisement_signature(payload),
    )


async def decode_packet(
    raw: bytes,
    received_at: datetime,
    *,
    gateway_key: str,
    connection: str,
    snr_db: float | None = None,
    rssi_dbm: float | None = None,
    known_keys: Container[str] = (),
    extra_notes: tuple[str, ...] = (),
) -> DecodeResult:
    """Normalize one over-the-air packet that the gateway radio received.

    The radio logs a packet before it checks any signature, so only an advert whose
    signature verifies here establishes a sender. Any other advert's key stays an
    unverified claim even when the same key belongs to a known contact, because
    anyone can transmit that key. The gateway is always a source report.
    """
    if received_at.tzinfo is None or received_at.utcoffset() != timedelta(0):
        return DecodeResult(None, "invalid_receive_time")
    if error := _packet_error(raw):
        return DecodeResult(None, error)
    parser = cast(_PacketParser, MeshcorePacketParser())
    parser.keep_channel_secrets = False
    # The SDK's default argument is one shared dict, so always supply a new one.
    fields = await parser.parsePacketPayload(raw, {})
    route_type, payload_type = fields.get("route_type"), fields.get("payload_type")
    hash_size, path = fields.get("path_hash_size"), fields.get("path")
    payload = fields.get("pkt_payload")
    if (
        not isinstance(route_type, int)
        or not isinstance(payload_type, int)
        or not isinstance(hash_size, int)
        or not isinstance(path, str)
        or not isinstance(payload, bytes)
        or min(route_type, payload_type) < 0
    ):
        return DecodeResult(None, "unreadable_packet")

    notes = [*extra_notes, "sender_unresolved"]
    if rssi_dbm is None and snr_db is None:
        notes.append("signal_not_reported")
    path_refs: tuple[str, ...] = ()
    if payload_type == PAYLOAD_TRACE:
        # A trace stores signal samples, not node references, in its path field.
        notes.append("trace_path_holds_signal_samples")
    else:
        step = hash_size * 2
        path_refs = tuple(path[index : index + step] for index in range(0, len(path), step))
        if path_refs:
            notes.append("path_references_unresolved")
            if route_type in {ROUTE_DIRECT, ROUTE_TRANSPORT_DIRECT}:
                notes.append("path_is_remaining_route")

    state = "encrypted_no_matching_key" if payload_type in _OPAQUE_TYPES else "decoded_by_radio"
    reason: str | None = None
    advert: _Advert | None = None
    sender_key: str | None = None
    if payload_type not in PACKET_TYPES:
        state, reason = "decoding_failed", "reserved_payload_type"
    elif payload_type == PAYLOAD_ADVERT:
        advert = _advert(fields, payload)
        if advert is None:
            state, reason = "decoding_failed", "malformed_advert"
        else:
            if advert.verified:
                sender_key = advert.claim.public_key
                notes.remove("sender_unresolved")
                notes.append("advert_signature_verified")
            else:
                notes.extend(("unverified_key_claim", "advert_signature_not_verified"))
            if advert.claim.public_key in known_keys:
                notes.append("advert_key_matches_radio_contact")
            if fields.get("transport_code") == "00000000":
                # Another node re-sent this advert, so an empty path proves nothing.
                notes.append("shared_advert_not_direct")
    elif payload_type in _OPAQUE_TYPES:
        notes.append("payload_not_decrypted")
    if reason:
        notes.append(reason)
    reported_at, time_state = _claimed_time(advert.timestamp if advert else None, received_at)
    return DecodeResult(
        MeshObservation(
            received_at=received_at,
            native_sender=None,
            native_destination=None,
            packet_id=0,
            gateway_id=None,
            channel=None,
            packet_type=PACKET_TYPES.get(payload_type, f"reserved_{payload_type}"),
            port=None,
            decode_state=state,
            authenticity="plaintext" if sender_key is None else "public_key_verified",
            ingest_class="live",
            via_mqtt=False,
            hop_start=0,
            hop_limit=0,
            rssi_dbm=rssi_dbm,
            snr_db=snr_db,
            fingerprint=packet_fingerprint(payload_type, raw[_path_offset(raw[0])], payload),
            fingerprint_kind="decoded_payload",
            position=advert.position if advert else None,
            notes=tuple(notes),
            reported_at=reported_at,
            reported_time_state=time_state,
            payload_bytes=len(payload),
            connection=connection,
            protocol="meshcore",
            sender_key=sender_key,
            gateway_key=gateway_key,
            key_claim=advert.claim if advert else None,
            path_refs=path_refs,
            route_type=route_type,
        ),
        reason,
    )


def _report(
    claim: PublicKeyClaim,
    received_at: datetime,
    *,
    gateway_key: str,
    connection: str,
    packet_type: str,
    ingest_class: str,
    notes: tuple[str, ...],
    position: PositionSample | None = None,
    telemetry: tuple[TelemetryValue, ...] = (),
    advert_time: int = 0,
) -> MeshObservation:
    """Build a non-traffic record from fields the connected radio reported."""
    identity = json.dumps(
        [
            packet_type,
            [claim.public_key, claim.name, claim.firmware, claim.role],
            [position.latitude, position.longitude] if position else None,
            [[value.name, value.value, value.unit] for value in telemetry],
            advert_time,
        ],
        separators=(",", ":"),
    )
    reported_at, time_state = _claimed_time(advert_time, received_at)
    return MeshObservation(
        received_at=received_at,
        native_sender=None,
        native_destination=None,
        packet_id=0,
        gateway_id=None,
        channel=None,
        packet_type=packet_type,
        port=None,
        decode_state="decoded_by_radio",
        authenticity="plaintext",
        ingest_class=ingest_class,
        via_mqtt=False,
        hop_start=0,
        hop_limit=0,
        rssi_dbm=None,
        snr_db=None,
        fingerprint=hashlib.sha256(identity.encode()).hexdigest(),
        fingerprint_kind="decoded_payload",
        position=position,
        telemetry=telemetry,
        notes=notes,
        reported_at=reported_at,
        reported_time_state=time_state,
        connection=connection,
        protocol="meshcore",
        sender_key=claim.public_key,
        gateway_key=gateway_key,
        key_claim=claim,
    )


def contact_observation(
    contact: Contact, received_at: datetime, *, gateway_key: str, connection: str
) -> MeshObservation:
    """Report a contact record. It is cached metadata, never a reception."""
    return _report(
        PublicKeyClaim(public_key=contact.public_key, name=contact.name, role=contact.role),
        received_at,
        gateway_key=gateway_key,
        connection=connection,
        packet_type="contact",
        ingest_class="device_cache",
        notes=("radio_contact_record", "source_attribution_unverified"),
        position=contact.position,
        advert_time=contact.advert_time,
    )


def local_observation(
    claim: PublicKeyClaim,
    received_at: datetime,
    *,
    connection: str,
    position: PositionSample | None = None,
    telemetry: tuple[TelemetryValue, ...] = (),
) -> MeshObservation:
    """Report the connected radio's own identity or status, never a reception."""
    return _report(
        claim,
        received_at,
        gateway_key=claim.public_key,
        connection=connection,
        packet_type="local_status" if telemetry else "local_identity",
        ingest_class="local_report",
        notes=("local_radio_report", "source_attribution_unverified"),
        position=position,
        telemetry=telemetry,
    )
