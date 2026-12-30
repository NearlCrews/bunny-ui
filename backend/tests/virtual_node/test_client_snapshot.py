"""A client receives the pinned firmware's configuration, without the radio's secrets."""

from pathlib import Path
from typing import cast

import pytest
from bunnyui_meshtastic.cached_packets import cached_packet_kind
from bunnyui_meshtastic.client_snapshot import (
    CONFIG_ONLY_NONCE,
    NODES_ONLY_NONCE,
    ClientSnapshot,
    SnapshotCapture,
    redact,
)
from bunnyui_meshtastic.generated.meshtastic import (
    field_metadata_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from bunnyui_meshtastic_direct.framing import FrameDecoder
from bunnyui_protocol_spike.fixtures import handshake
from google.protobuf.descriptor import Descriptor, FieldDescriptor

FIXTURES = Path(__file__).parents[3] / "experiments/protocol/fixtures"
PEER = 0x13572468
SECRETS = (
    b"fixture-private-key",
    b"fixture-admin-key",
    b"fixture-wifi-password",
    b"fixture-mqtt-password",
)


def transcript(name: str) -> list[bytes]:
    return list(FrameDecoder().feed((FIXTURES / f"firmware-2.8.3-{name}.bin").read_bytes()))


def parse(bodies: tuple[bytes, ...] | list[bytes]) -> list[mesh_pb2.FromRadio]:
    return [mesh_pb2.FromRadio.FromString(body) for body in bodies]


def capture(messages: list[mesh_pb2.FromRadio]) -> ClientSnapshot:
    collector = SnapshotCapture()
    for message in messages:
        collector.add(message)
    snapshot = collector.complete()
    assert snapshot is not None
    return snapshot


def owned_handshake() -> list[mesh_pb2.FromRadio]:
    return parse([item.SerializeToString() for item in handshake()])


@pytest.mark.parametrize(
    ("name", "nonce"),
    [("normal", 0x12345678), ("config-only", CONFIG_ONLY_NONCE), ("nodes-only", NODES_ONLY_NONCE)],
)
def test_recorded_firmware_responses_replay_identically(name: str, nonce: int) -> None:
    # Every answer comes from one full reading. The other two transcripts are independent
    # evidence for the shape of the partial responses.
    snapshot = capture(parse(transcript("normal")))
    expected = parse(transcript(name))
    for message in expected:
        if message.moduleConfig.HasField("mqtt"):
            message.moduleConfig.mqtt.proxy_to_client_enabled = False
    assert parse(snapshot.replay(nonce)) == expected


def test_replay_never_contains_a_secret_and_leaves_the_source_unchanged() -> None:
    original = owned_handshake()
    before = [item.SerializeToString() for item in original]
    snapshot = capture(original)
    for nonce in (42, CONFIG_ONLY_NONCE, NODES_ONLY_NONCE):
        encoded = b"".join(snapshot.replay(nonce))
        assert not [secret for secret in SECRETS if secret in encoded]
    assert b"fixture-private-key" in b"".join(before)
    assert [item.SerializeToString() for item in original] == before
    shown = parse(snapshot.replay(42))
    assert any(item.config.security.public_key == b"fixture-public-key" for item in shown)
    assert any(item.channel.settings.psk == b"\x01" for item in shown)
    assert not any(item.moduleConfig.mqtt.proxy_to_client_enabled for item in shown)


def sensitive_paths(
    descriptor: Descriptor, path: tuple[str, ...] = (), above: frozenset[str] = frozenset()
) -> list[tuple[tuple[str, ...], FieldDescriptor]]:
    found: list[tuple[tuple[str, ...], FieldDescriptor]] = []
    for field in descriptor.fields:
        current = (*path, field.name)
        marked = any(
            cast(field_metadata_pb2.FieldMetadata, value).sensitive
            for option, value in field.GetOptions().ListFields()
            if option.full_name == field_metadata_pb2.field_metadata.full_name
        )
        if marked:
            found.append((current, field))
        nested = field.message_type
        if nested is not None and nested.full_name not in above:
            found.extend(sensitive_paths(nested, current, above | {nested.full_name}))
    return found


def value_at(message: object, path: tuple[str, ...]) -> object:
    for name in path:
        message = getattr(message, name)
    return message


def test_every_sensitive_field_has_a_decision() -> None:
    original = owned_handshake()
    allowed = {"meshtastic.ChannelSettings.psk"}
    replayed = {item.WhichOneof("payload_variant") for item in original}
    checked: set[str] = set()
    for path, field in sensitive_paths(cast(Descriptor, mesh_pb2.FromRadio.DESCRIPTOR)):
        if path[0] not in replayed:
            # A whole message kind that no snapshot holds, such as a live packet.
            empty = mesh_pb2.FromRadio()
            getattr(empty, path[0]).SetInParent()
            assert redact(empty) is None, f"unreviewed replay of {'.'.join(path)}"
            continue
        source = next(
            (item for item in original if value_at(item, path) != field.default_value), None
        )
        assert source is not None, f"no fixture value for {'.'.join(path)}"
        shown = redact(source)
        assert shown is not None
        if field.full_name in allowed:
            assert value_at(shown, path) == value_at(source, path)
        else:
            assert value_at(shown, path) == field.default_value, f"leaked {'.'.join(path)}"
        checked.add(".".join(path))
    assert {
        "config.security.private_key",
        "config.bluetooth.fixed_pin",
        "deviceuiConfig.pin_code",
        "config.device_ui.pin_code",
    } <= checked


def test_an_unknown_section_or_field_is_dropped() -> None:
    # Config field 200, and an unknown field 1000 beside the known power section.
    assert redact(mesh_pb2.FromRadio.FromString(bytes.fromhex("2a05c20c020801"))) is None
    known = mesh_pb2.FromRadio()
    known.config.power.is_power_saving = True
    raw = known.SerializeToString() + bytes.fromhex("c23e03616263")
    shown = redact(mesh_pb2.FromRadio.FromString(raw))
    assert shown is not None
    assert shown.SerializeToString() == known.SerializeToString()


@pytest.mark.parametrize(
    "variant", ["packet", "log_record", "mqttClientProxyMessage", "xmodemPacket", "queueStatus"]
)
def test_other_messages_are_not_part_of_a_snapshot(variant: str) -> None:
    message = mesh_pb2.FromRadio()
    getattr(message, variant).SetInParent()
    assert redact(message) is None


def test_an_incomplete_response_never_becomes_a_snapshot() -> None:
    collector = SnapshotCapture()
    messages = owned_handshake()
    for message in messages[1:]:
        collector.add(message)
    assert collector.complete() is None
    for message in messages[:4]:
        collector.add(message)
    # A new response starts again instead of joining the interrupted one.
    for message in messages:
        collector.add(message)
    done = collector.complete()
    assert done is not None
    assert parse(done.replay(42)) == parse(capture(messages).replay(42))


def packet(port: portnums_pb2.PortNum, payload: bytes, rx_time: int) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket(id=77, to=0xFFFFFFFF, rx_time=rx_time, rx_snr=5.5)
    setattr(result, "from", PEER)
    result.hop_start, result.hop_limit = 3, 2
    result.decoded.portnum, result.decoded.payload = port, payload
    return result


def test_live_packets_advance_node_records_between_readings() -> None:
    snapshot = capture(parse(transcript("normal")))
    user = mesh_pb2.User(id="!13572468", long_name="Fictional Peer")
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, user.SerializeToString(), 1000))
    metrics = telemetry_pb2.Telemetry()
    metrics.device_metrics.battery_level = 55
    snapshot.keep_received(packet(portnums_pb2.TELEMETRY_APP, metrics.SerializeToString(), 1100))
    # An older and an unreadable packet leave the newer facts alone.
    late = mesh_pb2.User(id="!13572468", long_name="Older name")
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, late.SerializeToString(), 900))
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, b"\xff\xff", 1200))
    nodes = [item.node_info for item in parse(snapshot.replay(NODES_ONLY_NONCE))]
    peer = next(item for item in nodes if item.num == PEER)
    assert (peer.user.long_name, peer.last_heard, peer.hops_away) == ("Fictional Peer", 1200, 1)
    assert peer.device_metrics.battery_level == 55
    assert not any(item.node_info.num == PEER for item in parse(snapshot.replay(CONFIG_ONLY_NONCE)))


def test_requests_never_replace_a_known_user_measurement_or_status() -> None:
    snapshot = capture(owned_handshake())
    user = mesh_pb2.User(id="!13572468", long_name="Fictional", public_key=b"k" * 32)
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, user.SerializeToString(), 1000))
    metrics = telemetry_pb2.Telemetry()
    metrics.device_metrics.battery_level = 55
    battery = telemetry_pb2.Telemetry.DESCRIPTOR.fields_by_name["device_metrics"].number
    reading = packet(portnums_pb2.TELEMETRY_APP, metrics.SerializeToString(), 1001)
    snapshot.keep_received(reading)
    snapshot.keep_cached(reading, battery)
    status = mesh_pb2.StatusMessage(status="At home").SerializeToString()
    snapshot.keep_cached(
        packet(portnums_pb2.NODE_STATUS_APP, status, 1002), portnums_pb2.NODE_STATUS_APP
    )
    wanted = telemetry_pb2.Telemetry()
    wanted.device_metrics.SetInParent()
    for port, payload in (
        (portnums_pb2.NODEINFO_APP, b""),
        (portnums_pb2.TELEMETRY_APP, wanted.SerializeToString()),
        (portnums_pb2.NODE_STATUS_APP, b""),
    ):
        snapshot.keep_received(packet(port, payload, 1100))
    node = mesh_pb2.FromRadio.FromString(snapshot.nodes[PEER]).node_info
    assert node.user == user and node.device_metrics == metrics.device_metrics
    assert node.last_heard == 1100
    for port, kind, expected in (
        (portnums_pb2.TELEMETRY_APP, battery, metrics.SerializeToString()),
        (portnums_pb2.NODE_STATUS_APP, portnums_pb2.NODE_STATUS_APP, status),
    ):
        saved = mesh_pb2.FromRadio.FromString(snapshot.cached[PEER, port, kind]).packet
        assert saved.rx_time == 1100 and saved.decoded.payload == expected
    user.ClearField("public_key")
    user.long_name = "Renamed"
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, user.SerializeToString(), 1200))
    updated = mesh_pb2.FromRadio.FromString(snapshot.nodes[PEER]).node_info.user
    assert updated.long_name == "Renamed" and updated.public_key == b"k" * 32


def test_only_a_packet_from_the_air_marks_a_node_as_heard() -> None:
    snapshot = capture(parse(transcript("normal")))
    numbers = (0x10000001, 0x10000002, 0x10000003)
    air, broker, replayed = (packet(portnums_pb2.POSITION_APP, b"", 1000) for _ in numbers)
    for number, heard in zip(numbers, (air, broker, replayed), strict=True):
        setattr(heard, "from", number)
        heard.rx_snr, heard.rx_rssi = 7.5, -80
        heard.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_LORA
    broker.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_MQTT
    replayed.ClearField("rx_rssi")
    for heard in (air, broker, replayed):
        snapshot.keep_received(heard)
    # A later packet from the broker does not undo what the radio itself heard.
    broker.rx_time, broker.rx_snr = 1100, 0.0
    setattr(broker, "from", numbers[0])
    snapshot.keep_received(broker)
    nodes = {
        item.node_info.num: item.node_info
        for item in parse(snapshot.replay(NODES_ONLY_NONCE))
        if item.HasField("node_info")
    }
    assert [(nodes[n].heard_on_current_lora, nodes[n].snr) for n in numbers] == [
        (True, 7.5),
        (False, 0.0),
        (False, 0.0),
    ]


def test_cached_packets_follow_the_completion_and_keep_their_identity() -> None:
    snapshot = capture(parse(transcript("normal")))
    cached = packet(portnums_pb2.POSITION_APP, b"", 1000)
    snapshot.keep_cached(cached, portnums_pb2.POSITION_APP)
    for nonce in (42, NODES_ONLY_NONCE):
        replayed = parse(snapshot.replay(nonce))
        assert replayed[-2].config_complete_id == nonce
        assert replayed[-1].packet == cached
    assert not any(item.HasField("packet") for item in parse(snapshot.replay(CONFIG_ONLY_NONCE)))


def test_a_node_that_is_heard_again_takes_its_cached_packets_along() -> None:
    snapshot = capture(parse(transcript("normal")))
    old = mesh_pb2.Position(latitude_i=420000000, longitude_i=-830000000).SerializeToString()
    new = mesh_pb2.Position(latitude_i=421000000, longitude_i=-831000000).SerializeToString()
    metrics = telemetry_pb2.Telemetry()
    metrics.device_metrics.battery_level = 55
    battery = telemetry_pb2.Telemetry.DESCRIPTOR.fields_by_name["device_metrics"].number
    position = portnums_pb2.POSITION_APP
    snapshot.keep_cached(packet(position, old, 1000), position)
    snapshot.keep_cached(
        packet(portnums_pb2.TELEMETRY_APP, metrics.SerializeToString(), 1000), battery
    )

    def cached() -> dict[int | None, tuple[int, bytes]]:
        items = [i.packet for i in parse(snapshot.replay(NODES_ONLY_NONCE)) if i.HasField("packet")]
        # Each packet keeps the identity that the firmware would give it at the new time.
        return {cached_packet_kind(i): (i.rx_time, i.decoded.payload) for i in items}

    # Any packet moves the time. An app would otherwise set the node back to the first reading.
    snapshot.keep_received(packet(portnums_pb2.NODEINFO_APP, b"", 1100))
    assert cached() == {position: (1100, old), battery: (1100, metrics.SerializeToString())}
    # A request without a position moves only the time. A new position also replaces the old one.
    snapshot.keep_received(packet(position, b"", 1200))
    assert cached()[position] == (1200, old)
    snapshot.keep_received(packet(position, new, 1300))
    assert cached() == {position: (1300, new), battery: (1300, metrics.SerializeToString())}
    # An older packet changes nothing.
    snapshot.keep_received(packet(position, old, 1250))
    assert cached()[position] == (1300, new)


def test_position_and_environment_replay_keep_independent_payloads_with_the_same_id() -> None:
    snapshot = capture(parse(transcript("normal")))
    position = portnums_pb2.POSITION_APP
    telemetry = portnums_pb2.TELEMETRY_APP
    shared_kind = telemetry_pb2.Telemetry.DESCRIPTOR.fields_by_name["environment_metrics"].number
    assert shared_kind == position
    environment = telemetry_pb2.Telemetry()
    environment.environment_metrics.temperature = 23
    location = mesh_pb2.Position(latitude_i=420000000, longitude_i=-830000000)
    for port, payload in ((position, location), (telemetry, environment)):
        snapshot.keep_cached(packet(port, payload.SerializeToString(), 1000), shared_kind)

    def check_replay(at: int) -> None:
        cached = [
            item.packet
            for item in parse(snapshot.replay(NODES_ONLY_NONCE))
            if item.HasField("packet")
        ]
        assert {item.decoded.portnum: item.decoded.payload for item in cached} == {
            telemetry: environment.SerializeToString(),
            position: location.SerializeToString(),
        }
        assert all(
            item.rx_time == at and cached_packet_kind(item) == shared_kind for item in cached
        )

    environment.environment_metrics.temperature = 24
    snapshot.keep_received(packet(telemetry, environment.SerializeToString(), 1100))
    check_replay(1100)
    location.latitude_i += 10
    snapshot.keep_received(packet(position, location.SerializeToString(), 1200))
    check_replay(1200)


def test_a_named_target_hides_every_other_node() -> None:
    snapshot = capture(parse(transcript("normal")))
    for number in (PEER, 0x87654321):
        heard = packet(portnums_pb2.POSITION_APP, b"", 1000)
        setattr(heard, "from", number)
        snapshot.keep_received(heard)
        snapshot.keep_cached(heard, portnums_pb2.POSITION_APP)
    shown = parse(snapshot.replay(NODES_ONLY_NONCE, only=frozenset({PEER})))
    assert {item.node_info.num for item in shown if item.HasField("node_info")} == {
        snapshot.own_node,
        PEER,
    }
    assert {getattr(item.packet, "from") for item in shown if item.HasField("packet")} == {PEER}


def test_only_the_firmware_replay_id_marks_a_cached_packet() -> None:
    live = packet(portnums_pb2.POSITION_APP, b"", 1000)
    assert cached_packet_kind(live) is None
    value = (PEER * 2654435761 + 1000) & 0xFFFFFFFF
    live.id = (value * 2654435761 + portnums_pb2.POSITION_APP) & 0xFFFFFFFF
    assert cached_packet_kind(live) == portnums_pb2.POSITION_APP
