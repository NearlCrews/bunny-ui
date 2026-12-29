"""MeshCore packet limits, evidence labels, identity rules, and privacy."""

import asyncio
import hashlib
import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.ingestion import DecodeResult, MeshObservation
from bunnyui.domain.plugins import PluginContractError
from bunnyui.services.plugins import validate_provider_manifest
from bunnyui_meshcore import MANIFEST, codec
from bunnyui_meshcore.codec import (
    CodecError,
    contact_observation,
    decode_packet,
    display_name,
    full_public_key,
    parse_contact,
    parse_device_info,
    parse_self_info,
    supported_release,
)
from meshcore.events import EventType

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LOCAL = "a1" * 32
PEER = "b2" * 32


def packet(
    payload_type: int,
    payload: bytes,
    *,
    route: int = 1,
    path: bytes = b"",
    hash_size: int = 1,
    codes: bytes = b"\x01\x02\x00\x00",
    version: int = 0,
) -> bytes:
    header = version << 6 | payload_type << 2 | route
    encoded = (hash_size - 1) << 6 | len(path) // hash_size
    return bytes([header]) + (codes if route in {0, 3} else b"") + bytes([encoded]) + path + payload


def advert(
    *,
    key: str = PEER,
    at: int = int(NOW.timestamp()),
    kind: int = 2,
    location: tuple[int, int] | None = None,
    name: bytes = b"Hilltop",
) -> bytes:
    flags = kind | (0x10 if location else 0) | (0x80 if name else 0)
    fields = b"".join(value.to_bytes(4, "little", signed=True) for value in location or ())
    return (
        bytes.fromhex(key)
        + at.to_bytes(4, "little")
        + b"\x5a" * 64
        + bytes([flags])
        + fields
        + name
    )


def decode(raw: bytes, *, known_keys: frozenset[str] = frozenset()) -> DecodeResult:
    return asyncio.run(
        decode_packet(
            raw,
            NOW,
            gateway_key=LOCAL,
            connection="serial",
            snr_db=-3.25,
            rssi_dbm=-91.0,
            known_keys=known_keys,
        )
    )


def observed(raw: bytes) -> MeshObservation:
    result = decode(raw)
    assert result.observation is not None
    return result.observation


def self_info(*, key: str = LOCAL, name: bytes = b"Base") -> bytes:
    return (
        b"\x05\x01\x16\x16"
        + bytes.fromhex(key)
        + (42_000_000).to_bytes(4, "little", signed=True)
        + (-83_000_000).to_bytes(4, "little", signed=True)
        + bytes(4)
        + (910_525).to_bytes(4, "little")
        + (62_500).to_bytes(4, "little")
        + b"\x07\x05"
        + name
    )


def device_info(version: bytes = b"v1.19.0-0ec9083", protocol: int = 14) -> bytes:
    return (
        bytes([13, protocol, 175, 40])
        + (123_456).to_bytes(4, "little")
        + b"03-Dec-2026".ljust(12, b"\0")
        + b"Synthetic board".ljust(40, b"\0")
        + version.ljust(20, b"\0")
        + b"\0\0"
    )


def contact(
    *,
    key: str = PEER,
    name: bytes = b"Hilltop",
    kind: int = 2,
    location: tuple[int, int] = (42_100_000, -83_100_000),
    at: int = int(NOW.timestamp()) - 60,
) -> bytes:
    return (
        b"\x03"
        + bytes.fromhex(key)
        + bytes([kind, 0, 0xFF])
        + bytes(64)
        + name.ljust(32, b"\0")
        + at.to_bytes(4, "little")
        + b"".join(value.to_bytes(4, "little", signed=True) for value in location)
        + (1).to_bytes(4, "little")
    )


def test_manifest_is_observe_only() -> None:
    validate_provider_manifest(MANIFEST, frozenset({"observe:read"}))
    with pytest.raises(PluginContractError):
        validate_provider_manifest(MANIFEST, frozenset())
    assert MANIFEST.source_kind == "meshcore"
    assert MANIFEST.capabilities == frozenset({"observe"})
    assert MANIFEST.required_permissions == frozenset({"observe:read"})


def test_advert_is_a_visible_unverified_claim_without_a_sender() -> None:
    value = observed(packet(4, advert(location=(42_000_000, -83_000_000))))
    assert value.protocol == "meshcore" and value.packet_type == "advert"
    assert value.key_claim is not None
    assert value.key_claim.public_key == PEER
    assert (value.key_claim.name, value.key_claim.role) == ("Hilltop", "repeater")
    assert {"unverified_key_claim", "advert_signature_not_verified"} <= set(value.notes)
    assert value.sender_key is None and value.gateway_key == LOCAL
    assert value.native_sender is value.native_destination is value.gateway_id is None
    assert value.packet_id == 0 and value.authenticity == "plaintext"
    assert (value.rssi_dbm, value.snr_db) == (-91.0, -3.25)
    assert value.position is not None
    assert (value.position.latitude, value.position.longitude) == (42.0, -83.0)
    assert (value.reported_at, value.reported_time_state) == (NOW, "plausible")


def test_known_contact_match_is_noted_but_does_not_authenticate_an_advert() -> None:
    value = decode(packet(4, advert()), known_keys=frozenset({PEER})).observation
    assert value is not None
    assert "advert_key_matches_radio_contact" in value.notes
    assert "unverified_key_claim" in value.notes
    assert value.sender_key is None


def test_shared_advert_is_marked_because_its_empty_path_is_not_direct() -> None:
    shared = observed(packet(4, advert(), route=0, codes=bytes(4)))
    assert "shared_advert_not_direct" in shared.notes
    assert "shared_advert_not_direct" not in observed(packet(4, advert(), route=0)).notes


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"", "packet_truncated"),
        (b"\x05", "packet_truncated"),
        (b"\x05\x00", "packet_truncated"),
        (b"\x04\x01\x02\x03\x04", "packet_truncated"),
        (packet(2, b"x", path=b"\x01\x02")[:-2], "packet_truncated"),
        (packet(2, b"x", version=1), "unsupported_packet_version"),
        (packet(2, b"x", version=3), "unsupported_packet_version"),
        (b"\x09\xc1abcdx", "unsupported_path_encoding"),
        (b"\x09\x61" + bytes(66) + b"x", "path_size_limit"),
        (b"\x09\x96" + bytes(66) + b"x", "path_size_limit"),
        (packet(2, bytes(185)), "payload_size_limit"),
        (bytes(255), "packet_size_limit"),
    ],
)
def test_invalid_packets_are_rejected_before_the_sdk(
    raw: bytes, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> object:
        raise AssertionError("the SDK must not receive an invalid packet")

    monkeypatch.setattr(codec, "MeshcorePacketParser", forbidden)
    assert decode(raw) == DecodeResult(None, reason)


def test_largest_documented_packet_is_accepted() -> None:
    raw = packet(2, bytes(184), route=0, path=bytes(range(64)), hash_size=2)
    assert len(raw) == 254
    value = observed(raw)
    assert len(value.path_refs) == 32 and value.path_refs[:2] == ("0001", "0203")
    assert value.payload_bytes == 184 and value.route_type == 0


@pytest.mark.parametrize(
    ("hash_size", "expected"),
    [
        (1, ("aa", "00", "bb", "cc", "00", "dd")),
        (2, ("aa00", "bbcc", "00dd")),
        (3, ("aa00bb", "cc00dd")),
    ],
)
def test_path_references_keep_their_width_and_zero_bytes(
    hash_size: int, expected: tuple[str, ...]
) -> None:
    path = bytes.fromhex("aa00bbcc00dd")
    value = observed(packet(5, b"\x11body", path=path, hash_size=hash_size))
    assert value.path_refs == expected
    assert "path_references_unresolved" in value.notes
    assert value.sender_key is None
    direct = observed(packet(5, b"\x11body", route=2, path=path, hash_size=hash_size))
    assert "path_is_remaining_route" in direct.notes


def test_fingerprint_ignores_the_route_but_not_the_type_or_payload() -> None:
    body = b"same payload"
    flood = observed(packet(2, body))
    assert flood.fingerprint == hashlib.sha256(b"\x02" + body).hexdigest()
    assert flood.fingerprint_kind == "decoded_payload"
    for copy in (
        packet(2, body, path=b"\x01\x02\x03"),
        packet(2, body, route=0),
        packet(2, body, route=3, path=b"\x01\x02", hash_size=2),
    ):
        assert observed(copy).fingerprint == flood.fingerprint
    assert observed(packet(1, body)).fingerprint != flood.fingerprint
    assert observed(packet(2, body + b"!")).fingerprint != flood.fingerprint


def test_trace_uses_its_path_length_and_never_reports_signals_as_nodes() -> None:
    body = bytes(9) + b"\x01\x02"
    first = observed(packet(9, body, route=2, path=b"\x10"))
    second = observed(packet(9, body, route=2, path=b"\x10\x20"))
    assert first.fingerprint == hashlib.sha256(b"\x09\x01" + body).hexdigest()
    assert first.fingerprint != second.fingerprint
    assert first.path_refs == second.path_refs == ()
    assert "trace_path_holds_signal_samples" in second.notes


@pytest.mark.parametrize("payload_type", [0, 1, 2, 5, 6, 7, 8, 15])
def test_private_payloads_leave_only_metadata(payload_type: int) -> None:
    body = b"\x11\x22" + b"PRIVATE-MESSAGE-BODY"
    value = observed(packet(payload_type, body))
    assert value.decode_state == "encrypted_no_matching_key"
    assert value.ciphertext is None and value.key_claim is None
    text = json.dumps(asdict(value), default=str)
    assert "PRIVATE" not in text and body.hex() not in text
    assert value.payload_bytes == len(body)


@pytest.mark.parametrize("payload_type", [12, 13, 14])
def test_reserved_types_still_count_as_received_packets(payload_type: int) -> None:
    result = decode(packet(payload_type, b"x"))
    assert result.reason == "reserved_payload_type"
    assert result.observation is not None
    assert result.observation.packet_type == f"reserved_{payload_type}"
    assert result.observation.decode_state == "decoding_failed"


@pytest.mark.parametrize(
    "payload",
    [
        advert()[:100],
        advert(name=b"")[:-1] + b"\x12" + bytes(7),
        advert(key="00" * 32),
    ],
)
def test_malformed_adverts_are_traffic_without_a_claim(payload: bytes) -> None:
    result = decode(packet(4, payload))
    assert result.reason == "malformed_advert"
    assert result.observation is not None
    assert result.observation.key_claim is None and result.observation.position is None


def test_unusable_advert_fields_do_not_hide_the_claim() -> None:
    value = observed(packet(4, advert(name=b"bad\x07name", kind=9, location=(95_000_000, 0))))
    assert value.key_claim is not None and value.key_claim.public_key == PEER
    assert value.key_claim.name is None and value.key_claim.role is None
    assert value.position is None


@pytest.mark.parametrize(
    ("at", "state"),
    [
        (0, "absent"),
        (1_500_000_000, "before_2020"),
        (int((NOW + timedelta(minutes=5)).timestamp()), "plausible"),
        (int((NOW + timedelta(minutes=5)).timestamp()) + 1, "future"),
    ],
)
def test_sender_time_stays_a_labeled_claim(at: int, state: str) -> None:
    value = observed(packet(4, advert(at=at)))
    assert value.received_at == NOW and value.reported_time_state == state


def test_receive_time_must_be_utc() -> None:
    result = asyncio.run(
        decode_packet(
            packet(2, b"x"), NOW.replace(tzinfo=None), gateway_key=LOCAL, connection="tcp"
        )
    )
    assert result == DecodeResult(None, "invalid_receive_time")


def test_local_frames_keep_identity_and_drop_unusable_names() -> None:
    info = asyncio.run(parse_self_info(self_info()))
    assert (info.public_key, info.name, info.role) == (LOCAL, "Base", "companion")
    assert info.position is not None and info.position.origin == "local_report"
    assert asyncio.run(parse_self_info(self_info(name=b""))).name is None
    for frame in (self_info(name=b"")[:-1], self_info(name=b"x" * 33), self_info(key="00" * 32)):
        with pytest.raises(CodecError, match="malformed_self_info"):
            asyncio.run(parse_self_info(frame))


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("v1.18.0", True),
        ("1.19.2", True),
        ("v1.19.0-0ec9083", True),
        ("v1.17.9", False),
        ("v1.20.0", False),
        ("v1.190.0", False),
        ("v2.19.0", False),
        ("v1.19", False),
        ("v1.19.0 extra", False),
        ("", False),
    ],
)
def test_release_bounds(version: str, supported: bool) -> None:
    assert supported_release(version) is supported


def test_device_info_checks_the_release_and_layout() -> None:
    info = asyncio.run(parse_device_info(device_info()))
    assert (info.firmware, info.protocol) == ("v1.19.0-0ec9083", 14)
    for frame, reason in (
        (device_info(b"v1.17.0"), "unsupported_firmware"),
        (device_info(protocol=9), "unsupported_firmware"),
        (b"\x0d\x03", "unsupported_firmware"),
        (device_info()[:-1], "malformed_device_info"),
        (b"\x0d", "malformed_device_info"),
    ):
        with pytest.raises(CodecError, match=reason):
            asyncio.run(parse_device_info(frame))


def test_bluetooth_pin_is_cleared_before_the_sdk_reads_the_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames: list[bytes] = []

    class Reader:
        def __init__(self, dispatcher: object) -> None:
            del dispatcher
            self.keep_channel_secrets = True

        async def handle_rx(self, data: bytearray) -> None:
            assert not self.keep_channel_secrets
            frames.append(bytes(data))

    monkeypatch.setattr(codec, "MessageReader", Reader)
    with pytest.raises(CodecError):
        asyncio.run(parse_device_info(device_info()))
    assert frames[0][4:8] == bytes(4)
    assert (123_456).to_bytes(4, "little") not in frames[0]


def test_contact_is_cached_identity_and_never_a_reception() -> None:
    parsed = asyncio.run(parse_contact(contact(), EventType.NEXT_CONTACT))
    value = contact_observation(parsed, NOW, gateway_key=LOCAL, connection="tcp")
    assert value.ingest_class == "device_cache" and value.packet_type == "contact"
    assert value.sender_key == PEER and value.gateway_key == LOCAL
    assert value.rssi_dbm is value.snr_db is value.route_type is None
    assert value.path_refs == ()
    assert value.position is not None and value.position.origin == "device_cache"
    assert value.reported_at == NOW - timedelta(seconds=60)
    assert "source_attribution_unverified" in value.notes


def test_contact_bounds() -> None:
    for frame in (contact()[:-1], contact() + b"\0", contact(key="00" * 32)):
        with pytest.raises(CodecError, match="malformed_contact"):
            asyncio.run(parse_contact(frame, EventType.NEXT_CONTACT))
    empty = asyncio.run(parse_contact(contact(location=(0, 0), at=0), EventType.NEXT_CONTACT))
    assert empty.position is None and empty.advert_time == 0
    assert asyncio.run(parse_contact(contact(kind=0), EventType.NEXT_CONTACT)).transient


def test_sdk_never_logs_radio_content(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="meshcore")
    asyncio.run(parse_self_info(self_info()))
    asyncio.run(parse_contact(contact(), EventType.NEXT_CONTACT))
    decode(packet(5, b"\x11body"))
    assert [record for record in caplog.records if record.name == "meshcore"] == []


def test_key_and_name_normalization() -> None:
    assert full_public_key("AB" * 32) == "ab" * 32
    for value in ("ab" * 31, "ab" * 33, "00" * 32, "zz" * 32, "0x" + "ab" * 31, ""):
        assert full_public_key(value) is None
    assert display_name("Cabin 🏔️\0") == "Cabin 🏔️"
    assert display_name("x" * 32) == "x" * 32
    for value in ("x" * 33, "é" * 17, "a\x1bb", "a\x85b", "", "\0", None, 5):
        assert display_name(value) is None
