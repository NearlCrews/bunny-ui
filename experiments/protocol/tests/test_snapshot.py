"""Pinned protobuf and client-safe snapshot behavior."""

import json
from pathlib import Path

import pytest
from bunnyui_protocol_spike.fixtures import DEMO_NODE, DEMO_NONCE, handshake, snapshot
from bunnyui_protocol_spike.generated.meshtastic import mesh_pb2
from bunnyui_protocol_spike.snapshot import CONFIG_ONLY_NONCE, NODES_ONLY_NONCE, Snapshot


def label(message: mesh_pb2.FromRadio) -> str:
    kind = message.WhichOneof("payload_variant")
    if kind == "config":
        return f"config.{message.config.WhichOneof('payload_variant')}"
    if kind == "moduleConfig":
        return f"moduleConfig.{message.moduleConfig.WhichOneof('payload_variant')}"
    return str(kind)


def test_full_snapshot_preserves_order_and_echoes_new_nonce() -> None:
    original = handshake()
    replayed = snapshot().replay(42)
    assert [label(item) for item in replayed] == [label(item) for item in original]
    assert replayed[-1].config_complete_id == 42
    assert original[-1].config_complete_id == DEMO_NONCE


def test_special_nonces_match_independent_firmware_manifest() -> None:
    # Fixture construction is tested against a manifest extracted in a separate
    # source-review lane, not against another call to its own builder.
    manifest_path = Path(__file__).parents[2] / "firmware-simulator" / "expected-handshake.json"
    if not manifest_path.exists():
        pytest.fail("independent firmware handshake manifest is missing")
    manifest = json.loads(manifest_path.read_text())
    assert manifest["firmware_commit"] == "65961e2cd524f1746e855357c1991a9d3f639892"
    replay = snapshot().replay(42)
    assert [
        item.config.WhichOneof("payload_variant") for item in replay if item.HasField("config")
    ] == [section for section in manifest["config_order"]]
    assert [
        item.moduleConfig.WhichOneof("payload_variant")
        for item in replay
        if item.HasField("moduleConfig")
    ] == manifest["module_config_order"]
    assert [label(item) for item in replay[:5]] == [
        "my_info",
        "deviceuiConfig",
        "node_info",
        "metadata",
        "region_presets",
    ]
    config = snapshot().replay(CONFIG_ONLY_NONCE)
    nodes = snapshot().replay(NODES_ONLY_NONCE)
    assert [message.node_info.num for message in config if message.HasField("node_info")] == [
        DEMO_NODE
    ]
    assert [label(message) for message in nodes] == ["node_info", "node_info", "config_complete_id"]
    assert config[-1].config_complete_id == CONFIG_ONLY_NONCE
    assert nodes[-1].config_complete_id == NODES_ONLY_NONCE


def test_secret_redaction_and_proxy_override_do_not_mutate_source() -> None:
    original = handshake()
    snap = Snapshot.capture(original, DEMO_NONCE)
    replay = snap.replay(42)
    encoded = b"".join(message.SerializeToString() for message in replay)
    for marker in [
        b"fixture-private-key",
        b"fixture-admin-key",
        b"fixture-wifi-password",
        b"fixture-mqtt-password",
    ]:
        assert marker not in encoded
    security = next(item.config.security for item in replay if item.config.HasField("security"))
    assert security.public_key == b"fixture-public-key"
    mqtt = next(item.moduleConfig.mqtt for item in replay if item.moduleConfig.HasField("mqtt"))
    assert not mqtt.proxy_to_client_enabled
    assert any(item.moduleConfig.mqtt.proxy_to_client_enabled for item in original)
    channel = next(item.channel for item in replay if item.HasField("channel"))
    assert channel.settings.psk == b"\x01"
    assert any(item.config.security.private_key for item in original)


def test_snapshot_requires_complete_matching_nonce() -> None:
    with pytest.raises(ValueError, match="nonce"):
        Snapshot.capture(handshake(), 99)
    with pytest.raises(ValueError, match="requires"):
        Snapshot.capture(handshake()[:-1], DEMO_NONCE)


def test_a_restarted_handshake_replays_only_the_completed_response() -> None:
    messages = handshake()
    interrupted = [*messages[:5], *messages]
    assert Snapshot.capture(interrupted, DEMO_NONCE) == Snapshot.capture(messages, DEMO_NONCE)


def test_optional_rssi_and_receive_time_preserve_missing_and_zero() -> None:
    # Independent literal protobuf field encodings: FromRadio.packet=field2;
    # MeshPacket.rx_rssi=field12 (varint0), rx_time=field7 (fixed32zero).
    missing = mesh_pb2.FromRadio.FromString(bytes.fromhex("1200")).packet
    zero = mesh_pb2.FromRadio.FromString(bytes.fromhex("120760003d00000000")).packet
    assert missing.rx_rssi == zero.rx_rssi == 0
    assert not missing.HasField("rx_rssi")
    assert zero.HasField("rx_rssi")
    assert not missing.HasField("rx_time")
    assert zero.HasField("rx_time")
    reread = mesh_pb2.MeshPacket.FromString(zero.SerializeToString())
    assert reread.HasField("rx_rssi") and reread.HasField("rx_time")


def test_sensitive_handshake_fields_require_redaction_or_explicit_channel_key_exception() -> None:
    from typing import cast

    from bunnyui_protocol_spike.generated.meshtastic import field_metadata_pb2
    from bunnyui_protocol_spike.snapshot import HANDSHAKE_FIELDS, redact
    from google.protobuf.descriptor import Descriptor, FieldDescriptor

    def sensitive_paths(
        descriptor: Descriptor,
        path: tuple[str, ...] = (),
        ancestors: frozenset[str] = frozenset(),
    ) -> list[tuple[tuple[str, ...], FieldDescriptor]]:
        paths: list[tuple[tuple[str, ...], FieldDescriptor]] = []
        for field in descriptor.fields:
            if not path and field.name not in HANDSHAKE_FIELDS:
                continue
            current = (*path, field.name)
            metadata = next(
                (
                    cast(field_metadata_pb2.FieldMetadata, value)
                    for option, value in field.GetOptions().ListFields()
                    if option.full_name == field_metadata_pb2.field_metadata.full_name
                ),
                None,
            )
            if metadata is not None and metadata.sensitive:
                paths.append((current, field))
            nested = field.message_type
            if nested is not None and nested.full_name not in ancestors:
                paths.extend(sensitive_paths(nested, current, ancestors | {nested.full_name}))
        return paths

    def value_at_path(message: object, path: tuple[str, ...]) -> object:
        value = message
        for name in path:
            value = getattr(value, name)
        return value

    original = handshake()
    paths = sensitive_paths(cast(Descriptor, mesh_pb2.FromRadio.DESCRIPTOR))
    assert paths, "pinned descriptors must expose sensitive metadata"
    allowed_fields = {"meshtastic.ChannelSettings.psk"}
    visited_allowed: set[str] = set()
    visited_paths: set[str] = set()
    for path, field in paths:
        # Every declared secret needs a nondefault fixture sentinel. A newly
        # sensitive field therefore fails until its replay policy is exercised.
        source = next(
            (item for item in original if value_at_path(item, path) != field.default_value),
            None,
        )
        assert source is not None, f"missing sensitive fixture sentinel: {'.'.join(path)}"
        before = value_at_path(source, path)
        after = value_at_path(redact(source), path)
        if field.full_name in allowed_fields:
            assert after == before, "channel keys must remain functional in client replay"
            visited_allowed.add(field.full_name)
        else:
            assert after == field.default_value, f"sensitive value leaked: {'.'.join(path)}"
        assert value_at_path(source, path) == before, "redaction mutated the source"
        visited_paths.add(".".join(path))
    assert visited_allowed == allowed_fields
    assert {
        "config.bluetooth.fixed_pin",
        "deviceuiConfig.pin_code",
        "config.device_ui.pin_code",
    } <= visited_paths
