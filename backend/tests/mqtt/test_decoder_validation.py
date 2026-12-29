"""Decrypted candidates are validated before they count, with one port rule for each transport.

The established decryption helper is replaced with fixed output. These tests cover what the
decoder does with a candidate, not how a cipher or a key behaves.
"""

import hashlib
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from bunnyui.domain.ingestion import BrokerMessage, ChannelKey, DecodeResult, MeshObservation
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui_meshtastic import codec
from bunnyui_meshtastic.channel import ChannelDecodeError
from bunnyui_meshtastic.generated.meshtastic import (
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from bunnyui_meshtastic.ports import admissible_port
from bunnyui_meshtastic_mqtt import decode

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
KEY = ChannelKey("Synthetic", bytes(range(16)), "fictional-key")
CIPHERTEXT = b"fictional opaque bytes"
UNASSIGNED_PORT = next(port for port in range(1, 256) if port not in portnums_pb2.PortNum.values())


def data(port: int, payload: bytes = b"fictional body") -> mesh_pb2.Data:
    result = mesh_pb2.Data(payload=payload)
    result.portnum = cast(portnums_pb2.PortNum, port)
    return result


def packet(content: mesh_pb2.Data | bytes) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket(id=42, to=0xFFFFFFFF, hop_start=3, hop_limit=3)
    setattr(result, "from", 0x12345678)
    if isinstance(content, bytes):
        result.encrypted = content
    else:
        result.decoded.CopyFrom(content)
    return result


def from_mqtt(value: mesh_pb2.MeshPacket) -> DecodeResult:
    envelope = mqtt_pb2.ServiceEnvelope(
        packet=value, channel_id="Synthetic", gateway_id="!aabbccdd"
    )
    topic = "synthetic/2/e/Synthetic/!aabbccdd"
    return decode(BrokerMessage(topic, envelope.SerializeToString(), NOW), (KEY,))


def from_radio(value: mesh_pb2.MeshPacket) -> DecodeResult:
    return codec.decode_packet(
        value, NOW, receiver_id=0x87654321, channel=None, decoded_by_radio=True
    )


def observed(result: DecodeResult) -> MeshObservation:
    assert result.observation is not None, result.reason
    return result.observation


def decrypts_to(monkeypatch: pytest.MonkeyPatch, plaintext: bytes) -> None:
    def candidate(_ciphertext: bytes, **_options: Any) -> tuple[bytes, str, str]:
        return plaintext, KEY.id, KEY.mode

    monkeypatch.setattr(codec, "decrypt_configured", candidate)


def assert_not_decoded(value: MeshObservation, reason: str) -> None:
    """Check that a rejected candidate left only the header and the ciphertext identity."""
    assert value.fingerprint_kind == "ciphertext"
    assert value.fingerprint == hashlib.sha256(CIPHERTEXT).hexdigest()
    assert value.payload_bytes == len(CIPHERTEXT)
    assert value.port is None and value.packet_type == "encrypted" and value.key_id is None
    assert value.authenticity == "broker_reported"
    assert value.node_claim is value.position is value.neighbors is value.traceroute is None
    assert value.telemetry == () and not value.is_map_report
    assert reason in value.notes


@pytest.mark.parametrize(
    "plaintext",
    [
        pytest.param(b"\xff", id="malformed-protobuf"),
        pytest.param(b"", id="port-absent"),
        pytest.param(data(UNASSIGNED_PORT).SerializeToString(), id="unassigned-port"),
        pytest.param(data(512).SerializeToString(), id="above-private-range"),
    ],
)
def test_rejected_candidate_keeps_the_packet_opaque_and_recoverable(
    monkeypatch: pytest.MonkeyPatch, plaintext: bytes
) -> None:
    decrypts_to(monkeypatch, plaintext)
    result = from_mqtt(packet(CIPHERTEXT))
    value = observed(result)
    assert result.reason == "invalid_decrypted_data"
    assert value.decode_state == "encrypted_no_matching_key"
    assert_not_decoded(value, "invalid_decrypted_data")
    assert value.ciphertext == CIPHERTEXT
    # Durable storage keeps the ciphertext, so a corrected key can still be used later.
    assert decode_observation(encode_observation(value)) == value


@pytest.mark.parametrize(
    "port,payload,reason",
    [
        pytest.param(
            portnums_pb2.POSITION_APP, b"\xff", "invalid_metadata_payload", id="malformed-protobuf"
        ),
        pytest.param(
            portnums_pb2.NODEINFO_APP,
            mesh_pb2.User(
                id="!12345678", long_name="Fictional partial name", public_key=bytes(31)
            ).SerializeToString(),
            "invalid_public_key_length",
            id="valid-name-with-invalid-key",
        ),
        pytest.param(
            portnums_pb2.TELEMETRY_APP,
            telemetry_pb2.Telemetry(
                environment_metrics=telemetry_pb2.EnvironmentMetrics(
                    temperature=20, relative_humidity=float("nan")
                )
            ).SerializeToString(),
            "invalid_telemetry_number",
            id="valid-metric-before-invalid-metric",
        ),
    ],
)
def test_invalid_metadata_in_a_valid_packet_is_a_decoding_failure_without_its_body(
    monkeypatch: pytest.MonkeyPatch, port: int, payload: bytes, reason: str
) -> None:
    decrypts_to(monkeypatch, data(port, payload).SerializeToString())
    result = from_mqtt(packet(CIPHERTEXT))
    value = observed(result)
    assert result.reason == reason
    assert value.decode_state == "decoding_failed"
    assert_not_decoded(value, reason)
    # The configured key might open this body, so neither the record nor storage carries it.
    assert value.ciphertext is None
    assert decode_observation(encode_observation(value)) == value


@pytest.mark.parametrize(
    "reason", ["invalid_configured_key", "ambiguous_configured_keys", "channel_decoding_failed"]
)
def test_failure_without_a_candidate_remains_a_decoding_failure(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    def rejected(_ciphertext: bytes, **_options: Any) -> tuple[bytes, str, str]:
        raise ChannelDecodeError(reason)

    monkeypatch.setattr(codec, "decrypt_configured", rejected)
    result = from_mqtt(packet(CIPHERTEXT))
    value = observed(result)
    assert result.reason == reason
    assert value.decode_state == "decoding_failed" and value.ciphertext is None
    assert_not_decoded(value, reason)


def test_valid_candidate_is_decoded_without_its_ciphertext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b"fictional body"
    decrypts_to(monkeypatch, data(portnums_pb2.TEXT_MESSAGE_APP, body).SerializeToString())
    result = from_mqtt(packet(CIPHERTEXT))
    value = observed(result)
    assert result.reason is None and value.decode_state == "decrypted_by_hoptrellis"
    assert value.authenticity == "channel_encrypted" and value.key_id == KEY.id
    assert value.fingerprint_kind == "decoded_payload"
    assert value.fingerprint == hashlib.sha256(body).hexdigest()
    assert value.ciphertext is None and body.decode() not in repr(value)


@pytest.mark.parametrize(
    "port,accepted",
    [
        (0, False),
        (portnums_pb2.TEXT_MESSAGE_APP, True),
        (UNASSIGNED_PORT, False),
        (256, True),
        (300, True),
        (511, True),
        (512, False),
    ],
)
def test_radio_and_mqtt_share_one_port_rule(
    monkeypatch: pytest.MonkeyPatch, port: int, accepted: bool
) -> None:
    assert admissible_port(port) is accepted
    content = data(port)
    radio, gateway = from_radio(packet(content)), from_mqtt(packet(content))
    decrypts_to(monkeypatch, content.SerializeToString())
    decrypted = from_mqtt(packet(CIPHERTEXT))
    states = [observed(result).decode_state for result in (radio, gateway, decrypted)]
    if accepted:
        assert states == ["decoded_by_radio", "decoded_by_gateway", "decrypted_by_hoptrellis"]
        assert {observed(result).port for result in (radio, gateway, decrypted)} == {port}
    else:
        assert states == ["decoding_failed", "decoding_failed", "encrypted_no_matching_key"]
        assert radio.reason == gateway.reason == "unsupported_port"
        assert decrypted.reason == "invalid_decrypted_data"


@pytest.mark.parametrize(
    "port,name", [(portnums_pb2.PRIVATE_APP, "private"), (300, "unknown_port")]
)
def test_private_ports_keep_their_stored_packet_types(port: int, name: str) -> None:
    for result in (from_radio(packet(data(port))), from_mqtt(packet(data(port)))):
        assert observed(result).packet_type == name


def test_malformed_plaintext_from_a_radio_remains_a_decoding_failure() -> None:
    result = from_radio(packet(data(portnums_pb2.POSITION_APP, b"\xff")))
    value = observed(result)
    assert value.decode_state == "decoding_failed"
    assert result.reason == "invalid_metadata_payload"
    assert value.authenticity == "plaintext" and value.fingerprint_kind == "decoded_payload"
    assert value.port == portnums_pb2.POSITION_APP and value.position is None


@pytest.mark.parametrize("pki", [False, True])
def test_encrypted_packet_from_a_radio_is_not_plaintext(pki: bool) -> None:
    content = packet(CIPHERTEXT)
    content.pki_encrypted = pki
    value = observed(from_radio(content))
    assert value.decode_state == ("encrypted_to_other_node" if pki else "encrypted_no_matching_key")
    assert value.authenticity == "unverified"
    assert value.ciphertext == CIPHERTEXT and value.fingerprint_kind == "ciphertext"
    decoded = observed(from_radio(packet(data(portnums_pb2.TEXT_MESSAGE_APP))))
    assert decoded.authenticity == "plaintext"
