"""Pure MQTT decoder interoperability, provenance, bounds, and privacy acceptance."""

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from bunnyui.domain.ingestion import BrokerMessage, ChannelKey, ReceivedMessage
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui_meshtastic.codec import decode_stored
from bunnyui_meshtastic_mqtt import decode
from bunnyui_meshtastic_mqtt.channel import channel_hash
from bunnyui_meshtastic_mqtt.generated.meshtastic import (
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from google.protobuf.message import Message

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SENDER = 0x12345678
GATEWAY = "!aabbccdd"
KEY = ChannelKey("Synthetic", bytes(range(1, 17)), "fictional-key")


def packet(
    port: portnums_pb2.PortNum, payload: Message | bytes, **fields: Any
) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=42, hop_start=3, hop_limit=3, **fields)
    setattr(result, "from", SENDER)
    result.decoded.portnum = port
    result.decoded.payload = payload if isinstance(payload, bytes) else payload.SerializeToString()
    return result


def broker(
    mp: mesh_pb2.MeshPacket,
    *,
    channel: str = "Synthetic",
    topic: str | None = None,
    gateway: str = GATEWAY,
    retained: bool = False,
) -> BrokerMessage:
    envelope = mqtt_pb2.ServiceEnvelope(packet=mp, channel_id=channel, gateway_id=gateway)
    return BrokerMessage(
        topic or f"synthetic/US/2/e/{channel}/{gateway}",
        envelope.SerializeToString(),
        NOW,
        retained,
    )


def encrypt(mp: mesh_pb2.MeshPacket, key: ChannelKey = KEY) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket()
    result.CopyFrom(mp)
    data = result.decoded.SerializeToString()
    nonce = mp.id.to_bytes(8, "little") + getattr(mp, "from").to_bytes(4, "little") + bytes(4)
    if key.mode == "aes_ccm":
        aad = getattr(mp, "from").to_bytes(4, "little") + mp.to.to_bytes(4, "little")
        ciphertext = AESCCM(key.key, tag_length=12).encrypt(nonce[:13], data, aad)
    else:
        context = Cipher(algorithms.AES(key.key), modes.CTR(nonce)).encryptor()
        ciphertext = context.update(data) + context.finalize()
    result.encrypted = ciphertext
    result.channel = channel_hash(key)
    return result


def observation(message: BrokerMessage, keys: tuple[ChannelKey, ...] = ()):
    result = decode(message, keys)
    assert result.observation is not None, result.reason
    return result.observation


def test_independent_openssl_known_answer_fixture() -> None:
    path = Path(__file__).resolve().parents[3] / "plugins/meshtastic_mqtt/fixtures/openssl-ctr.json"
    vector = json.loads(path.read_text())
    mp = mesh_pb2.MeshPacket(
        to=vector["destination"],
        id=vector["packet_id"],
        encrypted=bytes.fromhex(vector["ciphertext_hex"]),
    )
    setattr(mp, "from", vector["sender"])
    key = ChannelKey(vector["channel"], bytes.fromhex(vector["key_hex"]), "openssl-fixture")
    # Authored fixture hashes are independent of the decoder's routing helper.
    expected_hash = 0
    for byte in key.name.encode() + key.key:
        expected_hash ^= byte
    mp.channel = expected_hash
    value = observation(broker(mp, channel=key.name), (key,))
    assert value.decode_state == "decrypted_by_hoptrellis"
    assert value.node_claim is not None and value.node_claim.name == "Synthetic Beacon"
    assert value.node_claim.native_id == vector["sender"]
    assert value.authenticity == "channel_encrypted" and value.key_id == "openssl-fixture"


@pytest.mark.parametrize("mode", ["aes_ctr", "aes_ccm"])
@pytest.mark.parametrize("length", [16, 32])
def test_configured_modes_and_key_sizes(mode: Literal["aes_ctr", "aes_ccm"], length: int) -> None:
    key = ChannelKey("Synthetic", bytes(range(length)), "typed-key", mode)
    mp = packet(portnums_pb2.NODEINFO_APP, mesh_pb2.User(id="!12345678", long_name="Synthetic"))
    result = observation(broker(encrypt(mp, key)), (key,))
    assert result.decode_state == "decrypted_by_hoptrellis"
    assert result.authenticity == "channel_encrypted"
    assert result.node_claim is not None and result.node_claim.name == "Synthetic"
    assert result.notes.count("mqtt_gateway_claim_unverified") == 1


@pytest.mark.parametrize("mode", ["aes_ctr", "aes_ccm"])
def test_a_stored_packet_decodes_later_exactly_as_it_would_have_on_arrival(
    mode: Literal["aes_ctr", "aes_ccm"],
) -> None:
    key = replace(KEY, mode=mode)
    message = broker(encrypt(packet(portnums_pb2.TEXT_MESSAGE_APP, b"Fictional"), key))
    stored = decode_observation(encode_observation(observation(message)))
    later = decode_stored(stored, key)
    assert later == observation(message, (key,))
    assert later is not None and later.message is not None
    assert later.message.text == "Fictional" and "Fictional" not in repr(later)
    # Records from before the hash was stored still name their channel.
    assert decode_stored(replace(stored, channel_hash=None), key) == later
    for other in (
        replace(stored, channel_hash=(channel_hash(key) + 1) % 256),
        replace(stored, channel="Other"),
        replace(stored, channel=None, channel_hash=None),
        replace(stored, packet_id=43),
        replace(stored, ciphertext=None),
        replace(stored, decode_state="encrypted_to_other_node"),
    ):
        assert decode_stored(other, key) is None


def test_aead_corruption_is_failed_without_fallback() -> None:
    key = replace(KEY, mode="aes_ccm")
    mp = encrypt(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional body"), key)
    mp.encrypted = mp.encrypted[:-1] + bytes([mp.encrypted[-1] ^ 1])
    result = decode(broker(mp), (key,))
    assert result.observation is not None
    assert result.observation.decode_state == "decoding_failed"
    assert result.reason == "channel_decoding_failed"
    assert result.observation.node_claim is None


def test_missing_key_and_pki_are_distinct_and_header_stays_observable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mp = encrypt(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional body"))
    missing = observation(broker(mp))
    assert missing.decode_state == "encrypted_no_matching_key"
    assert missing.native_sender == SENDER and missing.packet_id == 42
    assert missing.ciphertext == mp.encrypted and missing.port is None
    from bunnyui_meshtastic import codec as decoder

    def forbidden(*_args: Any, **_kwargs: Any):
        raise AssertionError("PKI must not try configured channel keys")

    monkeypatch.setattr(decoder, "decrypt_configured", forbidden)
    mp.pki_encrypted = True
    assert observation(broker(mp), (KEY,)).decode_state == "encrypted_to_other_node"
    mp.pki_encrypted = False
    assert observation(broker(mp, channel="PKI"), (KEY,)).decode_state == "encrypted_to_other_node"


def test_ambiguous_configured_keys_reject_without_guessing() -> None:
    mp = encrypt(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional body"))
    result = decode(broker(mp), (KEY, replace(KEY, id="second-configured-key")))
    assert result.observation is not None and result.observation.decode_state == "decoding_failed"
    assert result.reason == "ambiguous_configured_keys" and result.observation.key_id is None


def test_optional_rssi_zero_and_absence_and_implicit_snr_caveat() -> None:
    mp = packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional body")
    missing = observation(broker(mp))
    assert missing.rssi_dbm is None and missing.snr_db is None
    mp.rx_rssi = 0
    explicit = observation(broker(mp))
    assert explicit.rssi_dbm == 0 and explicit.snr_db == 0
    assert "snr_presence_implicit" in explicit.notes


def test_every_delivery_is_stateless_and_retained_is_excluded_class() -> None:
    message = broker(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional body"))
    live = observation(message)
    again = observation(message)
    retained = observation(replace(message, retained=True))
    assert live == again
    assert live.ingest_class == "live" and retained.ingest_class == "retained"
    assert live.fingerprint == retained.fingerprint
    assert live.authenticity == "broker_reported"


def test_neighbor_report_keeps_owner_direction_and_inner_signal() -> None:
    report = mesh_pb2.NeighborInfo(
        node_id=SENDER,
        node_broadcast_interval_secs=21600,
        neighbors=[mesh_pb2.Neighbor(node_id=1, snr=0), mesh_pb2.Neighbor(node_id=2, snr=-10)],
    )
    mp = packet(portnums_pb2.NEIGHBORINFO_APP, report, rx_snr=9, rx_rssi=0)
    value = observation(broker(mp))
    assert value.neighbors is not None and value.neighbors.reporter == SENDER
    assert [(row.native_id, row.snr_db) for row in value.neighbors.neighbors] == [(1, 0), (2, -10)]
    assert value.snr_db == 9 and value.rssi_dbm == 0
    assert value.neighbors.interval_seconds == 21600
    assert "zero_neighbor_requires_rf_evidence" in value.notes
    assert not hasattr(value, "links")


def test_neighbor_placeholder_and_reporter_mismatch() -> None:
    placeholder = mesh_pb2.NeighborInfo(node_id=SENDER, neighbors=[mesh_pb2.Neighbor()])
    value = observation(broker(packet(portnums_pb2.NEIGHBORINFO_APP, placeholder)))
    assert value.neighbors is not None and value.neighbors.neighbors == ()
    placeholder.node_id = 42
    result = decode(broker(packet(portnums_pb2.NEIGHBORINFO_APP, placeholder)))
    assert result.reason == "neighbor_reporter_mismatch"
    assert result.observation is not None and result.observation.neighbors is None


def test_neighbor_repeated_bounds_and_nonfinite_reject() -> None:
    report = mesh_pb2.NeighborInfo(node_id=SENDER, neighbors=[mesh_pb2.Neighbor(node_id=1)] * 65)
    result = decode(broker(packet(portnums_pb2.NEIGHBORINFO_APP, report)))
    assert result.reason == "too_many_neighbors"
    report = mesh_pb2.NeighborInfo(
        node_id=SENDER, neighbors=[mesh_pb2.Neighbor(node_id=1, snr=float("nan"))]
    )
    assert (
        decode(broker(packet(portnums_pb2.NEIGHBORINFO_APP, report))).reason
        == "invalid_neighbor_signal"
    )


def test_positions_preserve_optional_and_unset_values() -> None:
    missing = observation(
        broker(packet(portnums_pb2.POSITION_APP, mesh_pb2.Position(latitude_i=0)))
    )
    assert missing.position is None
    unset = observation(
        broker(packet(portnums_pb2.POSITION_APP, mesh_pb2.Position(latitude_i=0, longitude_i=0)))
    )
    assert unset.position is None
    sample = mesh_pb2.Position(
        latitude_i=0, longitude_i=110000000, precision_bits=24, time=100, timestamp=101
    )
    value = observation(broker(packet(portnums_pb2.POSITION_APP, sample)))
    assert value.position is not None
    assert value.position.latitude == 0 and value.position.longitude == 11
    assert (
        value.position.precision_bits == 24
        and value.position.fix_time == datetime.fromtimestamp(101, UTC)
    )


def test_map_report_is_metadata_not_traffic_and_location_opt_in() -> None:
    report = mqtt_pb2.MapReport(
        long_name="Synthetic Map",
        short_name="MAP",
        firmware_version="2.8.synthetic",
        latitude_i=450000000,
        longitude_i=110000000,
        position_precision=12,
    )
    mp = packet(portnums_pb2.MAP_REPORT_APP, report)
    value = observation(broker(mp, topic="synthetic/US/2/map/"))
    assert value.is_map_report and value.ingest_class == "map_report"
    assert value.position is None and value.node_claim is not None
    assert value.node_claim.firmware == "2.8.synthetic"
    report.has_opted_report_location = True
    value = observation(
        broker(packet(portnums_pb2.MAP_REPORT_APP, report), topic="synthetic/US/2/map/")
    )
    assert value.position is not None and value.position.origin == "map_report"


def test_telemetry_is_whitelisted_si_with_explicit_zero() -> None:
    report = telemetry_pb2.Telemetry(
        environment_metrics=telemetry_pb2.EnvironmentMetrics(
            temperature=0, relative_humidity=50, barometric_pressure=1000, gas_resistance=10
        )
    )
    values = observation(broker(packet(portnums_pb2.TELEMETRY_APP, report))).telemetry
    assert {(row.name, row.value, row.unit) for row in values} == {
        ("temperature", 273.15, "K"),
        ("relative_humidity", 0.5, "1"),
        ("pressure", 100000, "Pa"),
    }
    missing = telemetry_pb2.Telemetry(device_metrics=telemetry_pb2.DeviceMetrics())
    assert observation(broker(packet(portnums_pb2.TELEMETRY_APP, missing))).telemetry == ()


def test_retained_map_report_keeps_retained_delivery_and_metadata_origin() -> None:
    report = mqtt_pb2.MapReport(
        long_name="Fictional cached map",
        latitude_i=100000000,
        longitude_i=200000000,
        position_precision=15,
        has_opted_report_location=True,
    )
    value = observation(
        broker(
            packet(portnums_pb2.MAP_REPORT_APP, report),
            topic="synthetic/US/2/map/",
            retained=True,
        )
    )
    assert value.is_map_report and value.ingest_class == "retained"
    assert value.position is not None and value.position.origin == "map_report"
    assert "broker_retained_delivery" in value.notes and "map_report_not_traffic" in value.notes


def test_traceroute_scaling_lengths_unknown_and_no_reciprocal_invention() -> None:
    report = mesh_pb2.RouteDiscovery(
        route=[0xFFFFFFFF, 2], snr_towards=[-128, 0, 20], route_back=[3], snr_back=[4, 8]
    )
    mp = packet(portnums_pb2.TRACEROUTE_APP, report, via_mqtt=True)
    mp.decoded.request_id = 19
    route = observation(broker(mp)).traceroute
    assert route is not None and route.forward == (0xFFFFFFFF, 2)
    assert route.forward_snr_db == (None, None, 5) and route.reverse_snr_db == (1, 2)
    assert route.request_id == 19 and route.reverse == (3,)
    # Zero in a packet from MQTT is a hop over MQTT. The sentinel for unknown is not.
    assert route.forward_mqtt == (False, True, False) and route.reverse_mqtt == ()
    report.snr_back.pop()
    route = observation(broker(packet(portnums_pb2.TRACEROUTE_APP, report))).traceroute
    assert route is not None and route.reverse_snr_db == ()
    # Without a sign of MQTT, zero can be a measured signal.
    assert route.forward_mqtt == () and route.forward_snr_db == (None, 0, 5)


def test_a_reply_by_radio_shows_the_hop_of_its_request_over_mqtt() -> None:
    report = mesh_pb2.RouteDiscovery(route=[2], snr_towards=[0, -66], route_back=[2], snr_back=[0])
    report.snr_back.append(8)
    mp = packet(portnums_pb2.TRACEROUTE_APP, report)
    mp.decoded.request_id = 19
    route = observation(broker(mp)).traceroute
    assert route is not None
    assert route.forward_mqtt == (True, False) and route.forward_snr_db == (None, -16.5)
    # The reply itself came by radio, so its own zero is a measured signal.
    assert route.reverse_mqtt == () and route.reverse_snr_db == (0, 2)


@pytest.mark.parametrize(
    ("via_mqtt", "route", "towards", "back", "forward", "reverse"),
    [
        # Unknown stays unknown beside a hop over MQTT.
        (
            False,
            [2],
            [-128, 0],
            [8, 4],
            ((False, True), (None, None)),
            ((), (2, 1)),
        ),
        # No relay on the way there.
        (False, [], [0], [8], ((True,), (None,)), ((), (2,))),
        # The reply came over MQTT too, so its zero is not a signal either.
        (True, [2], [8, 0], [0, 4], ((False, True), (2, None)), ((True, False), (None, 1))),
    ],
)
def test_zero_in_a_reply_is_a_hop_over_mqtt_only_where_mqtt_was_possible(
    via_mqtt: bool,
    route: list[int],
    towards: list[int],
    back: list[int],
    forward: tuple[object, object],
    reverse: tuple[object, object],
) -> None:
    report = mesh_pb2.RouteDiscovery(
        route=route, snr_towards=towards, route_back=route, snr_back=back
    )
    mp = packet(portnums_pb2.TRACEROUTE_APP, report, via_mqtt=via_mqtt)
    mp.decoded.request_id = 19
    found = observation(broker(mp)).traceroute
    assert found is not None
    assert (found.forward_mqtt, found.forward_snr_db) == forward
    assert (found.reverse_mqtt, found.reverse_snr_db) == reverse


@pytest.mark.parametrize(
    "topic",
    [
        "wrong/2/e/Other/!aabbccdd",
        "wrong/2/e/Synthetic/!11223344",
        "wrong/2/json/Synthetic/!aabbccdd",
        "wrong/+/2/e/Synthetic/!aabbccdd",
    ],
)
def test_topic_envelope_agreement_and_only_supported_format(topic: str) -> None:
    result = decode(broker(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional"), topic=topic))
    assert result.observation is None


@pytest.mark.parametrize("gateway", ["unknown", "!00000000", "!ffffffff", "!aabbccdd/extra"])
def test_invalid_gateway_rejects(gateway: str) -> None:
    assert (
        decode(
            broker(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional"), gateway=gateway)
        ).observation
        is None
    )


@pytest.mark.parametrize("payload", [b"", b"\xff", b"\x0a\xff", bytes(4097)])
def test_malformed_and_oversized_envelopes(payload: bytes) -> None:
    result = decode(BrokerMessage("synthetic/US/2/e/Synthetic/!aabbccdd", payload, NOW))
    assert result.observation is None


def test_private_bodies_admin_and_config_never_returned() -> None:
    sentinel = b"FICTIONAL_PRIVATE_BODY_SENTINEL"
    for port in (portnums_pb2.TEXT_MESSAGE_APP, portnums_pb2.ADMIN_APP, portnums_pb2.PRIVATE_APP):
        value = observation(broker(packet(port, sentinel)))
        assert sentinel.decode() not in repr(value)
        assert sentinel not in asdict(value).values()
        assert value.node_claim is value.position is value.neighbors is None
        assert value.telemetry == () and value.traceroute is None
        assert not hasattr(value, "payload") and not hasattr(value, "body")
        decoded_cipher = observation(broker(encrypt(packet(port, sentinel))), (KEY,))
        assert decoded_cipher.ciphertext is None
        assert sentinel.decode() not in repr(decoded_cipher)


def test_readable_text_has_no_channel_to_answer_on_and_no_verified_sender() -> None:
    value = packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional words", channel=3)
    expected = ReceivedMessage(None, "fictional words")
    assert observation(broker(value)).message == expected
    assert observation(broker(value, retained=True)).message == expected
    assert observation(broker(encrypt(value)), (KEY,)).message == expected
    assert observation(broker(encrypt(value))).message is None
    # A broker can claim public-key encryption, but it proves nothing here.
    value.to, value.pki_encrypted = 0x0A000001, True
    assert observation(broker(value)).message == replace(expected, direct=True)


def test_size_strings_route_and_payload_bounds() -> None:
    long_user = mesh_pb2.User(id="!12345678", long_name="x" * 40)
    assert (
        decode(broker(packet(portnums_pb2.NODEINFO_APP, long_user))).reason
        == "invalid_metadata_string"
    )
    route = mesh_pb2.RouteDiscovery(route=list(range(33)))
    assert decode(broker(packet(portnums_pb2.TRACEROUTE_APP, route))).reason == "route_too_long"
    assert (
        decode(broker(packet(portnums_pb2.TEXT_MESSAGE_APP, bytes(1025)))).reason
        == "payload_too_large"
    )
    mp = mesh_pb2.MeshPacket(encrypted=bytes(257))
    assert decode(broker(mp)).reason == "encrypted_size_limit"


def test_node_claim_identity_and_public_key_whitelist() -> None:
    public = bytes(range(32))
    user = mesh_pb2.User(
        id="!12345678",
        long_name="Synthetic",
        short_name="TEST",
        public_key=public,
        macaddr=b"\x01\x02\x03\x04\x05\x06",
    )
    value = observation(broker(packet(portnums_pb2.NODEINFO_APP, user)))
    assert value.node_claim is not None and value.node_claim.public_key == public
    assert value.authenticity == "broker_reported"
    assert not hasattr(value.node_claim, "private_key") and not hasattr(value.node_claim, "macaddr")
    user.id = "!11223344"
    assert (
        decode(broker(packet(portnums_pb2.NODEINFO_APP, user))).reason
        == "node_claim_sender_mismatch"
    )
    user.id, user.public_key = "!12345678", bytes(31)
    assert (
        decode(broker(packet(portnums_pb2.NODEINFO_APP, user))).reason
        == "invalid_public_key_length"
    )


def test_header_bounds_time_and_map_topic_mismatch() -> None:
    mp = packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional")
    mp.hop_start = 8
    assert decode(broker(mp)).reason == "invalid_packet_header"
    mp.hop_start, mp.rx_snr = 3, float("inf")
    assert decode(broker(mp)).reason == "invalid_packet_signal"
    mp.rx_snr = 0
    assert (
        decode(replace(broker(mp), received_at=NOW.replace(tzinfo=None))).reason
        == "invalid_receive_time"
    )
    assert decode(broker(mp, topic="synthetic/US/2/map/")).reason == "map_topic_payload_mismatch"


def test_decoder_output_never_carries_cipher_after_configured_decode_or_failure() -> None:
    for body in (b"fictional text", b"\xff"):
        mp = encrypt(packet(portnums_pb2.POSITION_APP, body))
        result = decode(broker(mp), (KEY,))
        assert result.observation is not None and result.observation.ciphertext is None
    mp = encrypt(packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional"))
    result = decode(broker(mp), (replace(KEY, key=b"\x01"),))
    assert result.reason == "invalid_configured_key"
    assert result.observation is not None and result.observation.ciphertext is None


def test_duplicate_neighbors_and_nonfinite_telemetry_are_not_admitted() -> None:
    report = mesh_pb2.NeighborInfo(
        node_id=SENDER,
        neighbors=[mesh_pb2.Neighbor(node_id=1, snr=5), mesh_pb2.Neighbor(node_id=1, snr=6)],
    )
    result = decode(broker(packet(portnums_pb2.NEIGHBORINFO_APP, report)))
    assert result.reason == "duplicate_neighbor"
    assert result.observation is not None and result.observation.neighbors is None
    report_telemetry = telemetry_pb2.Telemetry(
        environment_metrics=telemetry_pb2.EnvironmentMetrics(temperature=float("nan"))
    )
    result = decode(broker(packet(portnums_pb2.TELEMETRY_APP, report_telemetry)))
    assert result.reason == "invalid_telemetry_number"
    assert result.observation is not None and result.observation.telemetry == ()


def test_gateway_reported_time_preserves_presence_without_changing_host_time() -> None:
    mp = packet(portnums_pb2.TEXT_MESSAGE_APP, b"fictional")
    absent = observation(broker(mp))
    assert absent.reported_at is None and absent.reported_time_state == "absent"
    for timestamp, state in (
        (0, "before_2020"),
        (100, "before_2020"),
        (int(NOW.timestamp()), "plausible"),
        (int(NOW.timestamp()) + 86400, "future"),
    ):
        mp.rx_time = timestamp
        value = observation(broker(mp))
        assert value.reported_at == datetime.fromtimestamp(timestamp, UTC)
        assert value.reported_time_state == state
        assert value.received_at == NOW


def test_payload_size_survives_body_redaction_and_opaque_input() -> None:
    body = b"fictional body"
    plain = packet(portnums_pb2.TEXT_MESSAGE_APP, body)
    assert observation(broker(plain)).payload_bytes == len(body)
    encrypted = encrypt(plain)
    assert observation(broker(encrypted)).payload_bytes == len(encrypted.encrypted)
    value = observation(broker(encrypted), (KEY,))
    assert value.payload_bytes == len(body) and value.ciphertext is None
