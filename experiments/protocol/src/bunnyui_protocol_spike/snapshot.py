"""In-memory snapshot replay with no connection back to the physical radio."""

from collections.abc import Iterable
from dataclasses import dataclass

from .generated.meshtastic import mesh_pb2

CONFIG_ONLY_NONCE = 69420
NODES_ONLY_NONCE = 69421
HANDSHAKE_FIELDS = frozenset(
    {
        "my_info",
        "deviceuiConfig",
        "metadata",
        "region_presets",
        "channel",
        "config",
        "moduleConfig",
        "node_info",
        "fileInfo",
    }
)


def redact(source: mesh_pb2.FromRadio) -> mesh_pb2.FromRadio:
    """Copy before redacting, never changing the private source snapshot.

    Unknown fields are dropped from client replay. This avoids forwarding newly
    introduced secret fields before their disclosure policy has been reviewed.
    Channel keys intentionally remain available under the virtual-node contract.
    """
    result = mesh_pb2.FromRadio()
    result.CopyFrom(source)
    result.DiscardUnknownFields()
    kind = result.WhichOneof("payload_variant")
    if kind == "config":
        section = result.config.WhichOneof("payload_variant")
        if section == "security":
            result.config.security.ClearField("private_key")
            result.config.security.ClearField("admin_key")
        elif section == "network":
            result.config.network.ClearField("wifi_psk")
        elif section == "bluetooth":
            result.config.bluetooth.ClearField("fixed_pin")
        elif section == "device_ui":
            result.config.device_ui.ClearField("pin_code")
    elif kind == "deviceuiConfig":
        result.deviceuiConfig.ClearField("pin_code")
    elif kind == "moduleConfig" and result.moduleConfig.HasField("mqtt"):
        result.moduleConfig.mqtt.ClearField("password")
        result.moduleConfig.mqtt.proxy_to_client_enabled = False
    return result


@dataclass(frozen=True)
class Snapshot:
    """A completed synthetic/source handshake, stored as immutable wire payloads."""

    frames: tuple[bytes, ...]
    own_node: int

    @classmethod
    def capture(cls, messages: Iterable[mesh_pb2.FromRadio], nonce: int) -> Snapshot:
        frames: list[bytes] = []
        own_node: int | None = None
        complete = False
        for message in messages:
            kind = message.WhichOneof("payload_variant")
            if kind == "config_complete_id":
                if message.config_complete_id != nonce:
                    raise ValueError("configuration nonce does not match")
                complete = True
                break
            if kind == "my_info":
                frames.clear()
                own_node = message.my_info.my_node_num
            # Asynchronous packets, logs, proxy requests, and session keys are not
            # a configuration snapshot and must not enter the replay.
            if own_node is not None and kind in HANDSHAKE_FIELDS:
                frames.append(redact(message).SerializeToString(deterministic=True))
        if not complete or own_node is None:
            raise ValueError("snapshot requires my_info and matching completion")
        return cls(tuple(frames), own_node)

    def replay(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        """Replay in captured order, including firmware's special nonce behavior."""
        messages: list[mesh_pb2.FromRadio] = []
        for payload in self.frames:
            message = mesh_pb2.FromRadio.FromString(payload)
            kind = message.WhichOneof("payload_variant")
            if nonce == NODES_ONLY_NONCE and kind != "node_info":
                continue
            if (
                nonce == CONFIG_ONLY_NONCE
                and kind == "node_info"
                and message.node_info.num != self.own_node
            ):
                continue
            messages.append(message)
        messages.append(mesh_pb2.FromRadio(config_complete_id=nonce))
        return messages
