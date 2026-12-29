"""Golden evidence from the pinned upstream Linux simulator, without hardware."""

import hashlib
import json
from pathlib import Path

import pytest
from bunnyui_protocol_spike.framing import FrameDecoder, frame
from bunnyui_protocol_spike.generated.meshtastic import mesh_pb2
from bunnyui_protocol_spike.snapshot import Snapshot

FIXTURES = Path(__file__).parents[1] / "fixtures"


def read_capture(scenario: str) -> tuple[list[mesh_pb2.FromRadio], dict[str, object]]:
    path = FIXTURES / f"firmware-2.8.3-{scenario}.bin"
    metadata = json.loads(path.with_suffix(".json").read_text())
    wire = path.read_bytes()
    assert hashlib.sha256(wire).hexdigest() == metadata["sanitized_sha256"]
    decoder = FrameDecoder()
    messages = [mesh_pb2.FromRadio.FromString(payload) for payload in decoder.feed(wire)]
    decoder.finish()
    return messages, metadata


@pytest.mark.parametrize("scenario", ["normal", "config-only"])
def test_actual_firmware_replay_matches_sanitized_golden_bytes(scenario: str) -> None:
    messages, metadata = read_capture(scenario)
    assert len(messages) == metadata["frame_count"] == 46
    assert (
        next(item.metadata.firmware_version for item in messages if item.HasField("metadata"))
        == "2.8.3.65961e2"
    )
    nonce = messages[-1].config_complete_id
    replay = Snapshot.capture(messages, nonce).replay(nonce)
    actual = b"".join(frame(item.SerializeToString(deterministic=True)) for item in replay)
    assert actual == (FIXTURES / f"firmware-2.8.3-{scenario}.bin").read_bytes()
    for item in replay:
        if item.HasField("deviceuiConfig"):
            assert not item.deviceuiConfig.pin_code
        if item.HasField("config") and item.config.HasField("device_ui"):
            assert not item.config.device_ui.pin_code
        if item.HasField("config") and item.config.HasField("bluetooth"):
            assert not item.config.bluetooth.fixed_pin
        if item.HasField("config") and item.config.HasField("security"):
            assert not item.config.security.private_key
            assert not item.config.security.admin_key
        if item.HasField("config") and item.config.HasField("network"):
            assert not item.config.network.wifi_psk
        if item.HasField("moduleConfig") and item.moduleConfig.HasField("mqtt"):
            assert not item.moduleConfig.mqtt.password
            assert not item.moduleConfig.mqtt.proxy_to_client_enabled


def test_actual_nodes_only_matches_cached_normal_snapshot() -> None:
    normal, _ = read_capture("normal")
    nodes, _ = read_capture("nodes-only")
    assert len(nodes) == 2
    replay = Snapshot.capture(normal, normal[-1].config_complete_id).replay(69421)
    assert [item.SerializeToString(deterministic=True) for item in replay] == [
        item.SerializeToString(deterministic=True) for item in nodes
    ]
