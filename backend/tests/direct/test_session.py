"""Pure direct PhoneAPI lifecycle, conservative provenance, bounds, and privacy."""

import hashlib
import json
import re
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.ingestion import ReceivedMessage
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui.domain.sources import RadioHealth, SourceHealth
from bunnyui_meshtastic import session as protocol
from bunnyui_meshtastic.generated.meshtastic import (
    channel_pb2,
    config_pb2,
    mesh_pb2,
    module_config_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from bunnyui_meshtastic.session import RadioSession, SessionError
from google.protobuf.message import DecodeError

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LOCAL = 0xAABBCCDD
PEER = 0x12345678
FIXTURES = Path(__file__).resolve().parents[3] / "plugins/meshtastic/fixtures"


def consume(session: RadioSession, frame: mesh_pb2.FromRadio, at: datetime = NOW):
    return session.consume(frame.SerializeToString(), at)


def identify(session: RadioSession, firmware: str = "2.8.3.65961e2") -> None:
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    consume(
        session,
        mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version=firmware)),
    )


def complete(session: RadioSession, nonce: int) -> None:
    consume(session, mesh_pb2.FromRadio(config_complete_id=nonce))


def ready(firmware: str = "2.8.3.65961e2") -> RadioSession:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    assert mesh_pb2.ToRadio.FromString(session.start()).want_config_id == 42
    identify(session, firmware)
    complete(session, 42)
    return session


def test_only_requested_metadata_can_qualify_a_board_for_owner_operations() -> None:
    session = ready()
    later = NOW + timedelta(seconds=20)
    metadata = mesh_pb2.FromRadio(
        metadata=mesh_pb2.DeviceMetadata(
            firmware_version="2.8.3.65961e2", hw_model=mesh_pb2.PORTDUINO
        )
    )
    consume(session, metadata, later)
    assert session.board is None and session.firmware_reported_at == NOW
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)), later)
    consume(session, metadata, later)
    consume(session, mesh_pb2.FromRadio(config_complete_id=nonce), later)
    assert session.board == mesh_pb2.PORTDUINO and session.firmware_reported_at == later


def test_only_a_fresh_local_device_config_can_qualify_the_management_role() -> None:
    session = ready()
    device = mesh_pb2.FromRadio()
    device.config.device.role = config_pb2.Config.DeviceConfig.CLIENT
    consume(session, device)
    assert session.role is None
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session, "2.8.3.65961e2")
    consume(session, device)
    complete(session, nonce)
    assert session.role == config_pb2.Config.DeviceConfig.CLIENT

    device.config.device.role = config_pb2.Config.DeviceConfig.ROUTER
    consume(session, device)
    assert session.role is None
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session, "2.8.3.65961e2")
    consume(session, device)
    complete(session, nonce)
    assert session.role == config_pb2.Config.DeviceConfig.ROUTER

    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session, "2.8.3.65961e2")
    complete(session, nonce)
    assert session.role is None


def packet(*, packet_id: int = 99, rssi: int | None = -70) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket(
        id=packet_id,
        to=0xFFFFFFFF,
        rx_time=int(NOW.timestamp()),
        hop_start=3,
        hop_limit=3,
        transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_LORA,
    )
    setattr(result, "from", PEER)
    if rssi is not None:
        result.rx_rssi = rssi
    result.decoded.portnum = portnums_pb2.POSITION_APP
    result.decoded.payload = mesh_pb2.Position(
        latitude_i=420000000, longitude_i=-830000000, precision_bits=32
    ).SerializeToString()
    return result


def listed(number: int, *, hops: int | None = 0, minutes: float = 10, **fields: Any):
    node = mesh_pb2.NodeInfo(
        num=number,
        snr=fields.pop("snr", 5.5),
        last_heard=int((NOW - timedelta(minutes=minutes)).timestamp()),
        **fields,
    )
    if hops is not None:
        node.hops_away = hops
    return mesh_pb2.FromRadio(node_info=node)


@pytest.mark.parametrize("firmware", ["2.8.3.65961e2", "2.9.0.abcdef0"])
def test_a_new_session_reports_once_whom_the_radio_heard_itself(firmware: str) -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    identify(session, firmware)
    direct = {PEER: 10, 0x20000001: 300}
    for number, minutes in direct.items():
        consume(session, listed(number, minutes=minutes))
    for frame in (
        listed(LOCAL),
        listed(0x20000002, hops=2),
        # Older firmware does not say how far away a radio is.
        listed(0x20000003, hops=None),
        listed(0x20000004, via_mqtt=True),
        listed(0x20000005, minutes=60 * 25),
        listed(0x20000006, minutes=-6),
        listed(0x20000007, snr=0),
    ):
        consume(session, frame)
    (report,) = consume(session, mesh_pb2.FromRadio(config_complete_id=42))
    assert report.ingest_class == "local_report" and report.packet_type == "neighborinfo"
    assert report.native_sender == LOCAL and report.neighbors is not None
    assert report.neighbors.reporter == LOCAL
    assert {entry.native_id: entry.heard_at for entry in report.neighbors.neighbors} == {
        number: NOW - timedelta(minutes=minutes) for number, minutes in direct.items()
    }
    assert decode_observation(encode_observation(report)).neighbors == report.neighbors

    # Later receptions are evidence of their own, so a probe repeats nothing.
    probe = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session, firmware)
    consume(session, listed(PEER, minutes=1))
    assert consume(session, mesh_pb2.FromRadio(config_complete_id=probe)) == ()


def test_neighbors_without_a_time_keep_the_form_that_they_always_had() -> None:
    session = ready()
    report = packet(rssi=None)
    setattr(report, "from", LOCAL)
    report.decoded.portnum = portnums_pb2.NEIGHBORINFO_APP
    report.decoded.payload = mesh_pb2.NeighborInfo(
        node_id=LOCAL, neighbors=[mesh_pb2.Neighbor(node_id=PEER, snr=5.5)]
    ).SerializeToString()
    (value,) = consume(session, mesh_pb2.FromRadio(packet=report))
    stored = encode_observation(value)
    assert stored["neighbors"]["neighbors"] == [{"native_id": PEER, "snr_db": 5.5}]
    assert decode_observation(stored).neighbors == value.neighbors


def test_restarted_startup_reports_only_the_completed_neighbor_catalog() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    identify(session)
    consume(session, listed(PEER))
    complete(session, 41)
    identify(session)
    consume(session, listed(0x20000001))
    (report,) = consume(session, mesh_pb2.FromRadio(config_complete_id=42))
    assert report.neighbors is not None
    assert [entry.native_id for entry in report.neighbors.neighbors] == [0x20000001]


@pytest.mark.parametrize("index", [-1, 8])
def test_channel_slots_outside_the_catalog_are_rejected(index: int) -> None:
    session = ready()
    with pytest.raises(SessionError, match="channel_catalog_limit"):
        consume(session, mesh_pb2.FromRadio(channel={"index": index, "role": 1}))
    assert session.command_channels == set() and session.channel_names() == {}


def test_single_shared_schema_and_mqtt_compatibility_namespace() -> None:
    from bunnyui_meshtastic_mqtt.generated.meshtastic import mesh_pb2 as legacy

    assert legacy.MeshPacket is mesh_pb2.MeshPacket
    assert legacy.DESCRIPTOR is mesh_pb2.DESCRIPTOR


def test_only_safe_local_requests_and_correlated_liveness() -> None:
    session = ready()
    assert session.liveness_sequence == 1 and session.last_liveness_at == NOW
    heartbeat = mesh_pb2.ToRadio.FromString(session.heartbeat())
    assert heartbeat.WhichOneof("payload_variant") == "heartbeat"
    assert heartbeat.heartbeat.nonce == 0
    probe = mesh_pb2.ToRadio.FromString(session.probe())
    assert probe.WhichOneof("payload_variant") == "want_config_id"
    assert probe.want_config_id == 43 and session.ready and session.pending_probe
    # Neither random traffic nor an unsolicited queue status proves a fresh local response.
    consume(session, mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(free=2, maxlen=2)))
    assert consume(session, mesh_pb2.FromRadio(packet=packet()))[0].ingest_class == "device_cache"
    complete(session, 42)
    assert session.liveness_sequence == 1 and session.pending_probe
    with pytest.raises(SessionError, match="incomplete_configuration"):
        complete(session, 43)
    identify(session)
    at = NOW + timedelta(seconds=10)
    consume(session, mesh_pb2.FromRadio(config_complete_id=43), at)
    assert session.liveness_sequence == 2 and session.last_liveness_at == at
    assert not session.pending_probe
    complete(session, 43)
    assert session.liveness_sequence == 2


@pytest.mark.parametrize("nonce", [0, 1, 69420, 69421, 0xFFFFFFFF])
def test_reserved_nonces_never_generated_and_probes_are_fresh(nonce: int) -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: nonce)
    first = mesh_pb2.ToRadio.FromString(session.start()).want_config_id
    assert first not in {0, 1, 69420, 69421}
    identify(session)
    complete(session, first)
    second = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    assert second not in {0, 1, 69420, 69421, first}


def test_expected_identity_firmware_and_reboots_fail_closed() -> None:
    session = RadioSession("!aabbccdd")
    session.start()
    with pytest.raises(SessionError, match="radio_identity_mismatch"):
        consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=PEER)))
    assert not session.ready
    session = ready()
    with pytest.raises(SessionError, match="radio_rebooted"):
        consume(session, mesh_pb2.FromRadio(rebooted=True))
    assert not session.ready
    session = ready()
    with pytest.raises(SessionError, match="radio_rebooted"):
        consume(
            session,
            mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL, reboot_count=1)),
        )
    session = ready()
    session.probe()
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    with pytest.raises(SessionError, match="radio_firmware_changed"):
        consume(
            session,
            mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.4.test")),
        )


def test_boot_announcement_before_identity_keeps_the_request_but_not_its_channels() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    consume(session, named_channel("BeforeBoot"))
    assert consume(session, mesh_pb2.FromRadio(rebooted=True)) == ()
    assert session.last_reason == "radio_boot_announcement"
    assert session.pending_probe and not session.ready
    assert session.node_id is None and session.liveness_sequence == 0
    identify(session)
    # The original nonce still completes the handshake after the announcement.
    complete(session, 42)
    assert session.ready and session.liveness_sequence == 1
    mp = packet()
    mp.channel = 3
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert value.ingest_class == "live" and value.channel is None


def discarded_settings() -> tuple[mesh_pb2.FromRadio, ...]:
    """Every command and MQTT setting that an interrupted configuration response can hold."""
    lora = config_pb2.Config.LoRaConfig(hop_limit=5, tx_enabled=True, use_preset=True)
    mqtt = module_config_pb2.ModuleConfig.MQTTConfig(enabled=True, encryption_enabled=True)
    settings = {"name": "Discarded", "uplink_enabled": True, "downlink_enabled": True}
    return (
        mesh_pb2.FromRadio(channel={"index": 3, "role": 2, "settings": settings}),
        mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)),
        mesh_pb2.FromRadio(
            config=config_pb2.Config(network=config_pb2.Config.NetworkConfig(wifi_enabled=True))
        ),
        mesh_pb2.FromRadio(moduleConfig=module_config_pb2.ModuleConfig(mqtt=mqtt)),
    )


@pytest.mark.parametrize(
    "interruption",
    ["stale_completion", "reboot", "stale_probe", "restarted_response", "restarted_probe"],
)
def test_an_interrupted_configuration_leaves_no_setting_in_the_verified_session(
    interruption: str,
) -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42, retain_mqtt=True)
    session.start()
    nonce = 42
    if interruption in {"stale_probe", "restarted_probe"}:
        identify(session)
        complete(session, nonce)
        nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    for value in discarded_settings():
        consume(session, value)
    assert session.command_channels == {3} and session.command_hop_limit == 5
    if interruption == "reboot":
        consume(session, mesh_pb2.FromRadio(rebooted=True))
    elif interruption in {"stale_completion", "stale_probe"}:
        complete(session, nonce - 1)
    # A restarted case has no boundary frame. Only the next identity starts the new response.
    assert session.pending_probe
    identify(session)
    consume(session, mesh_pb2.FromRadio(channel={"index": 0, "role": 1}))
    complete(session, nonce)
    assert session.ready and not session.pending_probe
    assert session.command_channels == {0} and session.mqtt_channels == {0: ("", False, False)}
    assert session.command_hop_limit is None and session.command_tx_enabled is None
    assert session.mqtt_config is None and session.mqtt_ignore is None
    assert not session.mqtt_native_network and session.mqtt_channel_names() == {}
    assert session.mqtt_uplink_channels() == ()
    assert session.mqtt_command_readiness(proxy_connected=True) == (
        (),
        "mqtt_configuration_unverified",
    )
    # The next complete response supplies its own settings as usual.
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session)
    for value in discarded_settings():
        consume(session, value)
    complete(session, nonce)
    assert session.command_hop_limit == 5 and session.command_tx_enabled is True
    assert session.mqtt_command_readiness(proxy_connected=False) == ((3,), None)


@pytest.mark.parametrize("enabled", [True, False])
def test_the_radio_names_the_channels_that_it_also_sends_over_mqtt(enabled: bool) -> None:
    # No setting of BunnyUI asks the session to keep the MQTT account of the radio.
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    identify(session)
    for index, uplink in ((0, False), (2, True), (3, True)):
        settings = {"uplink_enabled": uplink, "downlink_enabled": not uplink}
        role = 1 if index == 0 else 2
        channel = {"index": index, "role": role, "settings": settings}
        consume(session, mesh_pb2.FromRadio(channel=channel))
    consume(session, mesh_pb2.FromRadio(channel={"index": 3, "role": 0}))
    mqtt = module_config_pb2.ModuleConfig.MQTTConfig(enabled=enabled, password="fictional")
    consume(session, mesh_pb2.FromRadio(moduleConfig=module_config_pb2.ModuleConfig(mqtt=mqtt)))
    complete(session, 42)
    assert session.mqtt_uplink_channels() == ((2,) if enabled else ())
    assert session.mqtt_config is None and session.mqtt_channels == {}


def test_a_restarted_response_needs_its_own_metadata() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42, retain_mqtt=True)
    session.start()
    # The interrupted response already supplied its identity, metadata, and settings.
    identify(session)
    for value in discarded_settings():
        consume(session, value)
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    assert session.command_channels == set() and session.mqtt_config is None
    with pytest.raises(SessionError, match="incomplete_configuration"):
        complete(session, 42)
    assert not session.ready and session.pending_probe and session.liveness_sequence == 0
    # The original nonce still completes once the restarted response is whole.
    identify(session)
    complete(session, 42)
    assert session.ready and session.liveness_sequence == 1


def test_identity_outside_a_pending_request_preserves_the_ready_configuration() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42, retain_mqtt=True)
    session.start()
    identify(session)
    for value in discarded_settings():
        consume(session, value)
    complete(session, 42)
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    assert session.ready and not session.pending_probe and session.liveness_sequence == 1
    assert session.command_channels == {3}
    assert session.command_hop_limit == 5 and session.command_tx_enabled is True
    assert session.mqtt_channel_names() == {3: "Discarded"}
    assert session.mqtt_command_readiness(proxy_connected=False) == ((3,), None)
    mp = packet()
    mp.channel = 3
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert value.ingest_class == "live" and value.channel == "Discarded"


def test_a_reply_that_overlaps_a_probe_is_read_without_changing_its_observation() -> None:
    session = ready()
    mp = packet()
    # Outside a probe the ordinary classification decides, so there is nothing to read here.
    assert session.reply_during_probe(mp, NOW, sent_at=NOW) is None
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    reply = session.reply_during_probe(mp, NOW, sent_at=NOW)
    assert reply is not None and reply.packet_id == mp.id and reply.position is not None
    assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].ingest_class == "device_cache"
    vector = json.loads((FIXTURES / "replay-ids.json").read_text())
    synthetic = packet(packet_id=vector["ids"]["position"], rssi=0)
    assert session.reply_during_probe(synthetic, NOW, sent_at=NOW) is None
    assert session.reply_during_probe(packet(rssi=None), NOW, sent_at=NOW) is None
    assert session.reply_during_probe(mp, NOW + timedelta(seconds=31), sent_at=NOW) is None
    # The radio received the reply during the probe, but delivers it only afterward.
    at = NOW + timedelta(seconds=10)
    identify(session)
    consume(session, mesh_pb2.FromRadio(config_complete_id=nonce), at)
    mp.rx_time = int((NOW + timedelta(seconds=5)).timestamp())
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp), at)
    assert value.ingest_class == "device_cache"
    assert "reception_predates_verification" in value.notes
    assert session.reply_during_probe(mp, at, sent_at=NOW + timedelta(seconds=4)) is not None
    assert session.reply_during_probe(mp, at, sent_at=NOW + timedelta(seconds=6)) is None


def test_boot_announcement_does_not_replace_identity_or_the_handshake_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boot = mesh_pb2.FromRadio(rebooted=True)
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    consume(session, boot)
    with pytest.raises(SessionError, match="incomplete_configuration"):
        complete(session, 42)
    session = RadioSession("!aabbccdd")
    session.start()
    consume(session, boot)
    with pytest.raises(SessionError, match="radio_identity_mismatch"):
        consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=PEER)))
    # Identity alone establishes a session, even before configuration completes.
    session = RadioSession("!aabbccdd")
    session.start()
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    with pytest.raises(SessionError, match="radio_rebooted"):
        consume(session, boot)
    # A later probe clears its own preamble, but the known identity remains.
    session = ready()
    session.probe()
    with pytest.raises(SessionError, match="radio_rebooted"):
        consume(session, boot)
    assert not session.ready
    monkeypatch.setattr(protocol, "MAX_HANDSHAKE_FRAMES", 2)
    session = RadioSession("!aabbccdd")
    session.start()
    consume(session, boot)
    consume(session, boot)
    with pytest.raises(SessionError, match="handshake_budget_exceeded"):
        consume(session, boot)


@pytest.mark.parametrize(
    "version", ["2.7.99", "invalid", "3.0.0", "2.8.3\nprivate", "2.8.3" + "a" * 65]
)
def test_unknown_or_old_protocol_versions_are_rejected(version: str) -> None:
    session = RadioSession("!aabbccdd")
    session.start()
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    with pytest.raises(SessionError, match="unsupported_firmware"):
        consume(
            session, mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version=version))
        )


def test_real_sanitized_firmware_handshake_independent_golden() -> None:
    wire = (FIXTURES / "firmware-2.8.3-normal.bin").read_bytes()
    manifest = json.loads((FIXTURES / "firmware-2.8.3-normal.json").read_text())
    assert hashlib.sha256(wire).hexdigest() == manifest["sanitized_sha256"]
    frames: list[bytes] = []
    offset = 0
    while offset < len(wire):
        assert wire[offset : offset + 2] == b"\x94\xc3"
        size = int.from_bytes(wire[offset + 2 : offset + 4], "big")
        frames.append(wire[offset + 4 : offset + 4 + size])
        offset += 4 + size
    identity = mesh_pb2.FromRadio.FromString(frames[0]).my_info.my_node_num
    session = RadioSession(f"!{identity:08x}", nonce_factory=lambda: manifest["nonce"])
    session.start()
    observations = [value for frame in frames for value in session.consume(frame, NOW)]
    assert session.ready and session.firmware == "2.8.3.65961e2"
    assert len(frames) == 46 and session.liveness_sequence == 1
    assert observations and all(value.ingest_class == "device_cache" for value in observations)


def test_live_signal_zero_is_preserved_but_missing_evidence_is_not_live() -> None:
    session = ready()
    value = consume(session, mesh_pb2.FromRadio(packet=packet(rssi=0)))[0]
    assert value.ingest_class == "live" and value.rssi_dbm == 0 and value.snr_db == 0
    assert value.decode_state == "decoded_by_radio" and value.gateway_id == LOCAL
    assert value.position is not None and value.position.origin == "position_packet"
    absent = consume(session, mesh_pb2.FromRadio(packet=packet(rssi=None)))[0]
    assert absent.ingest_class == "device_cache" and absent.rssi_dbm is None
    assert absent.position is not None and absent.position.origin == "device_cache"
    old = packet()
    old.rx_time = int((NOW - timedelta(seconds=1)).timestamp())
    assert consume(session, mesh_pb2.FromRadio(packet=old))[0].ingest_class == "device_cache"
    unknown = packet()
    unknown.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
    assert consume(session, mesh_pb2.FromRadio(packet=unknown))[0].ingest_class == "device_cache"


def test_rejected_radio_packets_count_separately_from_cached_packets() -> None:
    session = ready()
    cached = consume(session, mesh_pb2.FromRadio(packet=packet(rssi=None)))
    assert cached and cached[0].ingest_class == "device_cache"
    assert session.rejected_packets == 0
    invalid = packet()
    invalid.hop_limit = 8
    assert not consume(session, mesh_pb2.FromRadio(packet=invalid))
    assert session.rejected_packets == 1
    assert session.malformed_frames == session.unknown_frames == 0


@pytest.mark.parametrize("kind", ["position", "device", "environment", "status"])
def test_post_handshake_synthetic_cache_never_becomes_live(kind: str) -> None:
    vector = json.loads((FIXTURES / "replay-ids.json").read_text())
    session = ready()
    mp = packet(packet_id=vector["ids"][kind], rssi=0)
    if kind in {"device", "environment"}:
        report = telemetry_pb2.Telemetry()
        if kind == "device":
            report.device_metrics.battery_level = 0
        else:
            report.environment_metrics.temperature = 0
        mp.decoded.portnum = portnums_pb2.TELEMETRY_APP
        mp.decoded.payload = report.SerializeToString()
    elif kind == "status":
        mp.decoded.portnum = portnums_pb2.NODE_STATUS_APP
        mp.decoded.payload = b"fictional status body"
    value = consume(session, mesh_pb2.FromRadio(packet=mp))[0]
    assert value.ingest_class == "device_cache"
    assert "firmware_synthetic_cache_packet" in value.notes
    assert value.rssi_dbm is None and value.snr_db is None
    # Reconnect and full sync cannot turn the same replay into new RF evidence.
    again = consume(ready(), mesh_pb2.FromRadio(packet=mp))[0]
    assert again.ingest_class == "device_cache"


def test_preidentity_packet_has_no_buffer_and_node_snapshot_preserves_zero_metrics() -> None:
    session = RadioSession("!aabbccdd")
    session.start()
    assert consume(session, mesh_pb2.FromRadio(packet=packet())) == ()
    identify(session)
    node = mesh_pb2.NodeInfo(num=PEER, last_heard=int(NOW.timestamp()))
    node.user.id = "!12345678"
    node.user.long_name = "Fictional Node"
    node.device_metrics.battery_level = 0
    node.position.latitude_i = 420000000
    node.position.longitude_i = -830000000
    rows = consume(session, mesh_pb2.FromRadio(node_info=node))
    assert len(rows) == 3 and all(
        row.packet_id == 0 and row.ingest_class == "device_cache" for row in rows
    )
    assert any(row.telemetry and row.telemetry[0].value == 0 for row in rows)
    assert any(row.node_claim and row.node_claim.name == "Fictional Node" for row in rows)


def test_private_configuration_proxy_and_message_bodies_are_discarded() -> None:
    session = ready()
    secret = "fictional-private-sentinel"
    frame = mesh_pb2.FromRadio()
    frame.config.network.wifi_psk = secret
    assert consume(session, frame) == ()
    frame = mesh_pb2.FromRadio()
    frame.config.security.private_key = secret.encode()
    assert consume(session, frame) == ()
    frame = mesh_pb2.FromRadio()
    frame.channel.index = 0
    frame.channel.settings.name = "Synthetic"
    frame.channel.settings.psk = secret.encode()
    assert consume(session, frame) == ()
    frame = mesh_pb2.FromRadio()
    frame.mqttClientProxyMessage.topic = "synthetic/private"
    frame.mqttClientProxyMessage.data = secret.encode()
    assert consume(session, frame) == ()
    mp = packet()
    mp.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
    mp.decoded.payload = secret.encode()
    observation = consume(session, mesh_pb2.FromRadio(packet=mp))[0]
    # A rule can read the text of a channel message in memory. Nothing that is stored,
    # printed, or kept by the session has it.
    assert observation.message is not None and secret not in repr(observation)
    assert secret not in repr(encode_observation(observation))
    kept = replace(observation, message=None)
    assert secret not in repr(asdict(kept)) and secret not in repr(vars(session))


def damaged_node() -> bytes:
    """A stored node whose name is not valid UTF-8, as after a truncated character."""
    node = mesh_pb2.NodeInfo(num=PEER + 1)
    node.user.id = f"!{PEER + 1:08x}"
    node.user.long_name = "Fictional Node"
    wire = mesh_pb2.FromRadio(node_info=node).SerializeToString()
    damaged = wire.replace(b"Fictional Node", b"Fictional Nod\xff")
    with pytest.raises(DecodeError):
        mesh_pb2.FromRadio.FromString(damaged)
    return damaged


def test_damaged_catalog_record_is_skipped_and_counted_on_every_configuration_cycle() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    identify(session)
    # The radio replays the same stored record for each configuration request.
    for cycle in range(protocol.MAX_MALFORMED_FRAMES + 2):
        assert session.consume(damaged_node(), NOW) == ()
        assert session.last_reason == "malformed_radio_frame"
        assert session.malformed_frames == cycle + 1
        assert session.liveness_sequence == cycle and session.pending_probe
        complete(session, 42 + cycle)
        assert session.ready and session.liveness_sequence == cycle + 1
        session.probe()
        identify(session)
    node = mesh_pb2.NodeInfo(num=PEER)
    node.user.id = f"!{PEER:08x}"
    node.user.long_name = "Readable neighbor"
    (value,) = consume(session, mesh_pb2.FromRadio(node_info=node))
    assert value.node_claim is not None and value.node_claim.name == "Readable neighbor"


def test_malformed_frame_budget_is_bounded_within_one_configuration_cycle() -> None:
    session = ready()
    for _ in range(protocol.MAX_MALFORMED_FRAMES):
        assert session.consume(b"\xff", NOW) == ()
    assert session.ready and session.liveness_sequence == 1
    with pytest.raises(SessionError, match="malformed_radio_frame"):
        session.consume(b"\xff", NOW)
    assert session.malformed_frames == protocol.MAX_MALFORMED_FRAMES + 1


@pytest.mark.parametrize("damaged", ["identity", "metadata"])
def test_skipping_a_damaged_required_frame_cannot_complete_configuration(damaged: str) -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    if damaged == "identity":
        assert session.consume(b"\x1a\x05\x08", NOW) == ()
        with pytest.raises(SessionError, match="handshake_identity_missing"):
            consume(
                session,
                mesh_pb2.FromRadio(
                    metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")
                ),
            )
    else:
        consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
        wire = mesh_pb2.FromRadio(
            metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")
        ).SerializeToString()
        assert session.consume(wire.replace(b"2.8.3", b"2.8.\xff"), NOW) == ()
    assert session.malformed_frames == 1
    with pytest.raises(SessionError, match="incomplete_configuration"):
        complete(session, 42)
    assert not session.ready and session.liveness_sequence == 0


# The first frame has only an ID. The second has an empty submessage in field 23,
# which stands for a variant that a later firmware release could add.
@pytest.mark.parametrize("wire", [b"\x08\x01", bytes.fromhex("0801ba0100")])
def test_unknown_variant_is_skipped_without_counting_as_liveness(wire: bytes) -> None:
    assert mesh_pb2.FromRadio.FromString(wire).WhichOneof("payload_variant") is None
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    assert session.consume(wire, NOW) == ()
    assert not session.ready and session.liveness_sequence == 0
    identify(session)
    assert session.consume(wire, NOW) == ()
    complete(session, 42)
    assert session.ready and session.liveness_sequence == 1
    later = NOW + timedelta(seconds=30)
    for _ in range(protocol.MAX_MALFORMED_FRAMES * 2):
        assert session.consume(wire, later) == ()
    assert session.last_reason == "unsupported_radio_variant"
    assert session.unknown_frames == protocol.MAX_MALFORMED_FRAMES * 2 + 2
    assert session.malformed_frames == 0
    assert session.ready and session.liveness_sequence == 1 and session.last_liveness_at == NOW
    session.probe()
    assert session.consume(wire, later) == () and session.pending_probe


def named_channel(name: str) -> mesh_pb2.FromRadio:
    channel = mesh_pb2.FromRadio()
    channel.channel.index = 3
    channel.channel.settings.name = name
    return channel


@pytest.mark.parametrize("name", ["Ops/EOC", "#ares", "Net+1", "Équipe"])
def test_valid_local_channel_names_do_not_follow_mqtt_topic_rules(name: str) -> None:
    session = ready()
    assert consume(session, named_channel(name)) == ()
    mp = packet()
    mp.channel = 3
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert value.ingest_class == "live" and value.channel == name


@pytest.mark.parametrize("name", ["Unsafe\x1b[2J", "Line\nbreak", "C1\x9b", "x" * 33, ""])
def test_unusable_channel_name_is_discarded_without_ending_the_session(name: str) -> None:
    session = ready()
    consume(session, named_channel("Earlier"))
    assert consume(session, named_channel(name)) == ()
    assert session.last_reason == ("unusable_channel_name" if name else None)
    mp = packet()
    mp.channel = 3
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    # An older label must not describe a channel whose name has changed.
    assert session.ready and value.ingest_class == "live" and value.channel is None


def test_oversize_handshake_and_catalog_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    session = RadioSession("!aabbccdd")
    session.start()
    for payload in (b"x" * 513, b""):
        with pytest.raises(SessionError, match="radio_frame_size_limit"):
            session.consume(payload, NOW)
    monkeypatch.setattr(protocol, "MAX_HANDSHAKE_FRAMES", 2)
    session = RadioSession("!aabbccdd")
    session.start()
    identify(session)
    with pytest.raises(SessionError, match="handshake_budget_exceeded"):
        complete(session, 1)
    monkeypatch.setattr(protocol, "MAX_HANDSHAKE_FRAMES", 100)
    monkeypatch.setattr(protocol, "MAX_HANDSHAKE_BYTES", 1)
    session = RadioSession("!aabbccdd")
    session.start()
    with pytest.raises(SessionError, match="handshake_budget_exceeded"):
        identify(session)
    monkeypatch.setattr(protocol, "MAX_HANDSHAKE_BYTES", 10000)
    monkeypatch.setattr(protocol, "MAX_NODE_RECORDS", 1)
    session = ready()
    node = mesh_pb2.NodeInfo(num=PEER, user=mesh_pb2.User(id="!12345678"))
    consume(session, mesh_pb2.FromRadio(node_info=node))
    with pytest.raises(SessionError, match="node_catalog_limit"):
        consume(session, mesh_pb2.FromRadio(node_info=node))


def test_buffered_old_dump_cannot_supply_current_probe_preamble_or_channels() -> None:
    session = ready()
    channel = mesh_pb2.FromRadio()
    channel.channel.index = 7
    channel.channel.settings.name = "OldChannel"
    consume(session, channel)
    session.probe()
    identify(session)
    consume(session, channel)
    complete(session, 42)
    with pytest.raises(SessionError, match="incomplete_configuration"):
        complete(session, 43)
    identify(session)
    complete(session, 43)
    mp = packet()
    mp.channel = 7
    assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].channel is None
    consume(session, channel)
    session.probe()
    identify(session)
    complete(session, 44)
    assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].channel is None


def test_missing_epoch_and_future_radio_time_do_not_prove_live_reception() -> None:
    session = ready()
    for rx_time in (None, 0, int((NOW + timedelta(minutes=6)).timestamp())):
        mp = packet()
        if rx_time is None:
            mp.ClearField("rx_time")
        else:
            mp.rx_time = rx_time
        assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].ingest_class == "device_cache"
    # A changed identity behind an open TCP stream requires a new validated session.
    with pytest.raises(SessionError, match="radio_identity_mismatch"):
        consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=PEER)))
    assert not session.ready


def test_own_radio_reports_are_local_metadata_even_with_rf_shaped_fields() -> None:
    session = ready()
    mp = packet(rssi=0)
    setattr(mp, "from", LOCAL)
    value = consume(session, mesh_pb2.FromRadio(packet=mp))[0]
    assert value.ingest_class == "local_report"
    assert "local_radio_state_not_rf_reception" in value.notes
    assert value.rssi_dbm is None and value.snr_db is None


def test_cache_dedup_remembers_only_durably_acknowledged_normalized_fields() -> None:
    session = ready()
    node = mesh_pb2.NodeInfo(num=PEER, last_heard=int(NOW.timestamp()))
    node.user.id = f"!{PEER:08x}"
    node.user.long_name = "Fictional peer"
    node.position.latitude_i, node.position.longitude_i = 420000000, -830000000
    node.device_metrics.battery_level = 90
    rows = consume(session, mesh_pb2.FromRadio(node_info=node))
    assert len(rows) == 3
    # A dropped initial buffer or queue does not acknowledge any snapshot.
    assert len(consume(session, mesh_pb2.FromRadio(node_info=node))) == 3
    assert all(session.acknowledge_cache(value) for value in rows)
    node.last_heard += 1
    assert consume(session, mesh_pb2.FromRadio(node_info=node)) == ()
    assert session.snapshot_suppressed == 3
    node.device_metrics.battery_level = 10
    (changed,) = consume(session, mesh_pb2.FromRadio(node_info=node))
    assert changed.telemetry[0].value == 0.1
    assert session.acknowledge_cache(changed)
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session)
    complete(session, nonce)
    assert consume(session, mesh_pb2.FromRadio(node_info=node)) == ()


def test_cached_power_state_change_is_emitted_each_time_it_returns() -> None:
    session = ready()
    for level, name in (
        (55, "battery_level"),
        (101, "external_power"),
        (55, "battery_level"),
        (101, "external_power"),
    ):
        node = mesh_pb2.NodeInfo(num=PEER)
        node.device_metrics.battery_level = level
        node.device_metrics.voltage = 4
        (value,) = consume(session, mesh_pb2.FromRadio(node_info=node))
        assert [metric.name for metric in value.telemetry] == [name, "voltage"]
        assert session.acknowledge_cache(value)
        assert consume(session, mesh_pb2.FromRadio(node_info=node)) == ()
    assert session.snapshot_suppressed == 4


def test_snapshot_memory_has_a_bounded_node_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "MAX_NODE_RECORDS", 1)
    session = ready()
    mp = packet(rssi=None)
    (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert session.acknowledge_cache(value)
    setattr(mp, "from", PEER + 1)
    with pytest.raises(SessionError, match="snapshot_catalog_limit"):
        consume(session, mesh_pb2.FromRadio(packet=mp))


def test_own_neighbor_and_telemetry_are_current_local_reports_but_replay_stays_cache() -> None:
    session = ready()
    mp = packet()
    setattr(mp, "from", LOCAL)
    mp.ClearField("rx_time")
    mp.ClearField("rx_rssi")
    mp.decoded.portnum = portnums_pb2.NEIGHBORINFO_APP
    mp.decoded.payload = mesh_pb2.NeighborInfo(
        node_id=LOCAL, neighbors=[mesh_pb2.Neighbor(node_id=PEER, snr=-5)]
    ).SerializeToString()
    (report,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert report.ingest_class == "local_report" and report.neighbors is not None
    assert report.rssi_dbm is None and report.snr_db is None
    for battery in (90, 10):
        mp.decoded.portnum = portnums_pb2.TELEMETRY_APP
        mp.decoded.payload = telemetry_pb2.Telemetry(
            device_metrics=telemetry_pb2.DeviceMetrics(battery_level=battery)
        ).SerializeToString()
        (value,) = consume(session, mesh_pb2.FromRadio(packet=mp))
        assert value.ingest_class == "local_report" and value.telemetry[0].value == battery / 100
        assert value.rssi_dbm is None and value.snr_db is None
    # Pinned synthetic device telemetry uses the variant tag in its replay ID.
    mp.rx_time = int(NOW.timestamp())
    kind = telemetry_pb2.Telemetry.DESCRIPTOR.fields_by_name["device_metrics"].number
    replay = (LOCAL * 2654435761 + mp.rx_time) & 0xFFFFFFFF
    mp.id = ((replay * 2654435761 + kind) & 0xFFFFFFFF) or 1
    (cached,) = consume(session, mesh_pb2.FromRadio(packet=mp))
    assert cached.ingest_class == "device_cache"
    assert "firmware_synthetic_cache_packet" in cached.notes


@pytest.mark.parametrize("firmware", ["2.8.3.65961e2", "2.9.0.test"])
def test_only_the_radio_itself_reports_its_channel_utilization(firmware: str) -> None:
    def telemetry(utilization: float) -> mesh_pb2.MeshPacket:
        mp = packet()
        setattr(mp, "from", LOCAL)
        mp.decoded.portnum = portnums_pb2.TELEMETRY_APP
        mp.decoded.payload = telemetry_pb2.Telemetry(
            device_metrics=telemetry_pb2.DeviceMetrics(channel_utilization=utilization)
        ).SerializeToString()
        return mp

    session = ready(firmware)
    own = telemetry(30)
    own.ClearField("rx_time")
    own.ClearField("rx_rssi")
    own.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
    consume(session, mesh_pb2.FromRadio(packet=own))
    assert session.channel_utilization == pytest.approx(0.3)
    assert session.channel_utilization_at is not None
    # Received packets that name this radio as their sender change nothing.
    heard = telemetry(1)
    broker = telemetry(1)
    broker.via_mqtt = True
    broker.ClearField("rx_rssi")
    broker.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_MQTT
    peer = telemetry(1)
    setattr(peer, "from", PEER)
    for forged in (heard, broker, peer):
        consume(session, mesh_pb2.FromRadio(packet=forged))
        assert session.channel_utilization == pytest.approx(0.3)


def test_probe_and_clock_demotions_are_counted_and_clock_flag_can_recover() -> None:
    session = ready()
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    cached = packet(rssi=None)
    consume(session, mesh_pb2.FromRadio(packet=cached))
    assert session.probe_demotions == 0
    mp = packet()
    consume(session, mesh_pb2.FromRadio(packet=mp))
    assert session.demotion_counts == {"configuration_cache_or_pending_probe": 2}
    assert session.probe_demotions == 1
    identify(session)
    complete(session, nonce)
    mp.rx_time = 0
    consume(session, mesh_pb2.FromRadio(packet=mp))
    assert session.radio_time_untrusted
    assert session.demotion_counts["reception_predates_connection"] == 1
    # A new probe does not itself prove the reported packet clock recovered.
    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    identify(session)
    complete(session, nonce)
    assert session.radio_time_untrusted
    mp.rx_time = int(NOW.timestamp())
    assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].ingest_class == "live"
    assert not session.radio_time_untrusted


def test_encrypted_channel_hash_is_never_resolved_as_a_local_channel_index() -> None:
    session = ready()
    channel = mesh_pb2.FromRadio()
    channel.channel.index = 3
    channel.channel.settings.name = "Fictional"
    consume(session, channel)
    mp = packet()
    mp.channel = 3
    mp.ClearField("decoded")
    mp.encrypted = b"fictional opaque"
    assert consume(session, mesh_pb2.FromRadio(packet=mp))[0].channel is None


def test_unusable_catalog_fields_are_counted_without_discarding_real_demoted_packets() -> None:
    session = ready()
    invalid = mesh_pb2.NodeInfo(num=PEER)
    invalid.user.id = f"!{PEER:08x}"
    invalid.user.long_name = "Invalid\x01name"
    empty = mesh_pb2.NodeInfo(num=PEER + 1)
    empty.device_metrics.SetInParent()
    for cycle in range(3):
        assert consume(session, mesh_pb2.FromRadio(node_info=invalid)) == ()
        assert consume(session, mesh_pb2.FromRadio(node_info=empty)) == ()
        assert session.unusable_snapshots == 2 * (cycle + 1)
        if cycle < 2:
            nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
            identify(session)
            complete(session, nonce)
    # The same invalid payload as a genuine packet remains an observation,
    # with the normal conservative packet classification and decode state.
    real = packet(rssi=None)
    real.decoded.portnum = portnums_pb2.NODEINFO_APP
    real.decoded.payload = invalid.user.SerializeToString()
    (observed,) = consume(session, mesh_pb2.FromRadio(packet=real))
    assert observed.ingest_class == "device_cache" and observed.decode_state == "decoding_failed"
    assert session.unusable_snapshots == 6


def test_long_lived_gateway_cannot_promote_old_rf_queue_after_recovery() -> None:
    session = ready()
    # An open gateway does not prove fresh RF reception through its backend.
    at = NOW + timedelta(minutes=2)
    old = packet()
    old.rx_time = int((NOW + timedelta(seconds=45)).timestamp())
    value = consume(session, mesh_pb2.FromRadio(packet=old), at)[0]
    assert value.ingest_class == "device_cache"
    assert "reception_time_stale" in value.notes
    assert value.rssi_dbm is None and value.snr_db is None

    nonce = mesh_pb2.ToRadio.FromString(session.probe()).want_config_id
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)), at)
    consume(
        session,
        mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")),
        at,
    )
    consume(session, mesh_pb2.FromRadio(config_complete_id=nonce), at)
    # A recent queued packet predating the new completion remains conservative.
    old.rx_time = int((at - timedelta(seconds=1)).timestamp())
    value = consume(session, mesh_pb2.FromRadio(packet=old), at)[0]
    assert "reception_predates_verification" in value.notes
    assert value.ingest_class == "device_cache"
    old.rx_time = int(at.timestamp())
    assert consume(session, mesh_pb2.FromRadio(packet=old), at)[0].ingest_class == "live"


def test_neighbor_report_signal_and_bridge_origin_remain_separate() -> None:
    session = ready()
    mp = packet(rssi=-65)
    mp.rx_snr = 9
    mp.via_mqtt = True
    mp.decoded.portnum = portnums_pb2.NEIGHBORINFO_APP
    mp.decoded.payload = mesh_pb2.NeighborInfo(
        node_id=PEER,
        node_broadcast_interval_secs=21600,
        neighbors=[mesh_pb2.Neighbor(node_id=0x87654321, snr=0)],
    ).SerializeToString()
    value = consume(session, mesh_pb2.FromRadio(packet=mp))[0]
    assert value.ingest_class == "live" and value.via_mqtt
    assert value.rssi_dbm == -65 and value.snr_db == 9
    assert value.neighbors is not None and value.neighbors.reporter == PEER
    assert value.neighbors.neighbors[0].snr_db == 0
    assert "zero_neighbor_requires_rf_evidence" in value.notes


def test_later_minor_firmware_requires_its_own_verified_cache_profile() -> None:
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    consume(session, mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
    consume(
        session, mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.9.0.test"))
    )
    complete(session, 42)
    value = consume(session, mesh_pb2.FromRadio(packet=packet()))[0]
    assert session.ready and value.ingest_class == "device_cache"
    assert "firmware_cache_semantics_unverified" in value.notes


def text_packet(payload: bytes = b"ping", **changes: int) -> mesh_pb2.MeshPacket:
    result = packet(packet_id=901)
    result.channel = 1
    result.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
    result.decoded.payload = payload
    for name, value in changes.items():
        setattr(result.decoded if name in {"emoji", "portnum"} else result, name, value)
    return result


def received_text(value: mesh_pb2.MeshPacket) -> ReceivedMessage | None:
    session = ready()
    (observation,) = consume(session, mesh_pb2.FromRadio(packet=value))
    assert "ping" not in repr(observation)
    return observation.message


def test_a_text_packet_keeps_what_a_conversation_needs() -> None:
    assert received_text(text_packet()) == ReceivedMessage(1, "ping")
    assert received_text(text_packet("é".encode() * 120)) == ReceivedMessage(1, "é" * 120)
    assert received_text(text_packet(to=LOCAL)) == ReceivedMessage(1, "ping", direct=True)
    assert received_text(text_packet(to=LOCAL, pki_encrypted=True)) == ReceivedMessage(
        1, "ping", direct=True, verified=True
    )
    # The index of a channel that no radio has is not a channel to answer on.
    assert received_text(text_packet(channel=8)) == ReceivedMessage(None, "ping")
    tapback = text_packet(emoji=1)
    tapback.decoded.reply_id = 77
    assert received_text(tapback) == ReceivedMessage(1, "ping", reply_to=77, tapback=True)


@pytest.mark.parametrize(
    "value",
    [
        text_packet(b""),
        text_packet(b"\xff\xfe"),
        text_packet(b"nul\0byte"),
        text_packet(b"x" * 241),
    ],
    ids=["empty", "not-utf8", "nul", "too-long"],
)
def test_malformed_text_is_never_readable(value: mesh_pb2.MeshPacket) -> None:
    assert received_text(value) is None


def test_the_modem_preset_follows_the_current_radio_configuration() -> None:
    session = ready()
    assert session.modem_preset is None

    def configure(**values: int | bool) -> None:
        lora = config_pb2.Config.LoRaConfig(**values)  # pyright: ignore[reportArgumentType]
        consume(session, mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)))

    configure(use_preset=True, modem_preset=config_pb2.Config.LoRaConfig.MEDIUM_FAST)
    assert session.modem_preset == "MediumFast"
    # Custom radio settings have no known airtime, so no preset may stand in for them.
    configure(use_preset=False, modem_preset=config_pb2.Config.LoRaConfig.MEDIUM_FAST)
    assert session.modem_preset is None
    configure(use_preset=True, modem_preset=config_pb2.Config.LoRaConfig.LONG_FAST)
    session.probe()
    assert session.modem_preset is None


def configured(*names: tuple[int, int, str], **values: Any) -> RadioSession:
    """Answer one configuration request with some channels and LoRa settings."""
    session = RadioSession("!aabbccdd", nonce_factory=lambda: 42)
    session.start()
    identify(session)
    for index, role, name in names:
        channel = channel_pb2.Channel(index=index, role=role)  # pyright: ignore[reportArgumentType]
        channel.settings.name = name
        consume(session, mesh_pb2.FromRadio(channel=channel))
    lora = config_pb2.Config.LoRaConfig(**values)
    consume(session, mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)))
    assert session.settings_key is None
    complete(session, 42)
    return session


PRIMARY = (0, 1, "")
PRESET: dict[str, Any] = {"use_preset": True, "region": 1, "tx_enabled": True, "hop_limit": 3}
MANUAL: dict[str, Any] = {
    "region": 1,
    "tx_enabled": True,
    "channel_num": 20,
    "bandwidth": 250,
    "spread_factor": 11,
    "coding_rate": 5,
}


@pytest.mark.parametrize(
    ("base", "changed"),
    [
        *(
            (PRESET, change)
            for change in (
                {"region": 3},
                {"modem_preset": 4},
                {"coding_rate": 8},
                {"channel_num": 20},
                {"override_frequency": 906.875},
                {"frequency_offset": 0.01},
                {"tx_power": 20},
                {"tx_enabled": False},
                {"sx126x_rx_boosted_gain": True},
                {"fem_lna_mode": 1},
                {"ignore_incoming": [7]},
                {"ignore_mqtt": True},
                {"use_preset": False},
            )
        ),
        *((MANUAL, change) for change in ({"bandwidth": 125}, {"spread_factor": 12})),
        ({**PRESET, "modem_preset": 13}, {"coding_rate": 7}),
        (MANUAL, {"coding_rate": 8}),
        (MANUAL, {"channel_num": 21}),
        ({**PRESET, "override_frequency": 906.875}, {"override_frequency": 907.125}),
    ],
)
def test_settings_that_change_a_link_have_another_key(
    base: dict[str, Any], changed: dict[str, Any]
) -> None:
    first, second = configured(PRIMARY, **base), configured(PRIMARY, **{**base, **changed})
    assert first.settings_key is not None and second.settings_key is not None
    assert first.settings_key != second.settings_key
    # The same settings of a later session have the same key.
    assert configured(PRIMARY, **base).settings_key == first.settings_key


@pytest.mark.parametrize(
    ("base", "ignored"),
    [
        (PRESET, {"hop_limit": 7}),
        (PRESET, {"override_duty_cycle": True, "pa_fan_disabled": True, "config_ok_to_mqtt": True}),
        # The firmware takes these three from the preset.
        (PRESET, {"bandwidth": 125, "spread_factor": 7, "coding_rate": 4}),
        # A preset keeps its own coding rate until a higher one is set.
        (PRESET, {"coding_rate": 5}),
        ({**PRESET, "modem_preset": 9}, {"coding_rate": 8}),
        ({**PRESET, "modem_preset": 9}, {"coding_rate": 5}),
        ({**PRESET, "modem_preset": 13}, {"coding_rate": 6}),
        (MANUAL, {"modem_preset": 4}),
        ({**MANUAL, "override_frequency": 906.875}, {"channel_num": 21}),
    ],
)
def test_settings_that_change_no_link_keep_the_key(
    base: dict[str, Any], ignored: dict[str, Any]
) -> None:
    kept = configured(PRIMARY, **{**base, **ignored}).settings_key
    assert kept is not None and kept == configured(PRIMARY, **base).settings_key


def test_the_primary_channel_can_decide_the_frequency() -> None:
    def key(*names: tuple[int, int, str], **values: Any) -> str | None:
        return configured(*names, **{**PRESET, **values}).settings_key

    unnamed = key(PRIMARY)
    # An unnamed channel uses the name of the preset, and secondary channels decide nothing.
    assert unnamed == key((0, 1, "LongFast")) == key((3, 1, ""), (1, 2, "Harbor"))
    assert key((0, 1, "Harbor")) not in (None, unnamed)
    # Without this name the frequency is unknown, unless a setting states it.
    assert key((1, 2, "Harbor")) is None
    assert key(channel_num=20) is not None and key(channel_num=20) == key(PRIMARY, channel_num=20)
    assert key(PRIMARY, channel_num=20) == key((0, 1, "Harbor"), channel_num=20)


def test_a_key_ends_with_its_configuration_and_shows_no_name() -> None:
    session = configured((0, 1, "Harbor"), **PRESET)
    key = session.settings_key
    assert key is not None and re.fullmatch(r"[0-9a-f]{64}", key)
    health = RadioHealth.of(SourceHealth(state="connected"), key)
    assert key not in repr(health) and replace(health, dropped=1).radio_settings_key == key
    session.probe()
    assert session.settings_key is None
    # A part of the next configuration decides nothing.
    lora = config_pb2.Config.LoRaConfig(channel_num=20)
    consume(session, mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)))
    assert session.ready and session.settings_key is None
