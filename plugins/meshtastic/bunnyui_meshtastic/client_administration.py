"""Settings writes of an app, completed with the values that the app never received.

This runs only in the process that owns the radio. The stored values stay in its memory.
"""

from bunnyui_meshtastic.client_snapshot import REDACTED_CONFIG, REDACTED_MODULES
from bunnyui_meshtastic.command_wire import encode_packet
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2


class StoredSettings:
    """The sections of the latest complete configuration that a client sees redacted."""

    def __init__(self) -> None:
        self._open: dict[str, mesh_pb2.FromRadio] = {}
        self._stored: dict[str, mesh_pb2.FromRadio] = {}
        # Sections that BunnyUI wrote and has not read again. None means an uncertain write.
        self._written: dict[str, mesh_pb2.FromRadio | None] = {}
        # Those that the reading in progress can still show with their earlier value.
        self._older: set[str] = set()

    def add(self, message: mesh_pb2.FromRadio) -> None:
        kind = message.WhichOneof("payload_variant")
        if kind == "my_info":
            self._open = {}
        elif kind == "config":
            section = message.config.WhichOneof("payload_variant")
            if section in REDACTED_CONFIG:
                self._open[section] = message
        elif kind == "moduleConfig":
            section = message.moduleConfig.WhichOneof("payload_variant")
            if section in REDACTED_MODULES:
                self._open[section] = message

    def complete(self) -> None:
        self._stored, self._open = self._open, {}
        for section, message in tuple(self._written.items()):
            if section not in self._older:
                # This reading began after the write, so the radio's own answer counts.
                del self._written[section]
            elif message is None:
                self._stored.pop(section, None)
            else:
                self._stored[section] = message
        self._older.clear()

    def written(self, message: admin_pb2.AdminMessage, *, known: bool, reading: bool) -> None:
        """Take over a section that was just sent to the radio, with its hidden values."""
        value = mesh_pb2.FromRadio()
        kind = message.WhichOneof("payload_variant")
        if kind == "set_config":
            section = message.set_config.WhichOneof("payload_variant")
            value.config.CopyFrom(message.set_config)
        elif kind == "set_module_config":
            section = message.set_module_config.WhichOneof("payload_variant")
            value.moduleConfig.CopyFrom(message.set_module_config)
        else:
            return
        if section not in REDACTED_CONFIG and section not in REDACTED_MODULES:
            return
        self._written[section] = value if known else None
        if known:
            self._stored[section] = value
        else:
            # Nobody knows the stored value now, so a save that needs it is refused.
            self._stored.pop(section, None)
        if reading:
            self._older.add(section)
        else:
            self._older.discard(section)

    def merge(self, message: admin_pb2.AdminMessage) -> admin_pb2.AdminMessage | None:
        """Restore each hidden field that the app left blank, or refuse the whole write.

        An app can replace a hidden value by sending a new one. It cannot clear one,
        because a blank value is what every app receives.
        """
        result = admin_pb2.AdminMessage()
        result.CopyFrom(message)
        result.DiscardUnknownFields()
        # The radio needs no key for its own connection, and the app only has BunnyUI's.
        result.ClearField("session_passkey")
        kind = result.WhichOneof("payload_variant")
        if kind == "set_config":
            section = result.set_config.WhichOneof("payload_variant")
            hidden = REDACTED_CONFIG.get(section or "", ())
            if not hidden:
                return result
            stored = self._stored.get(section or "")
            if section is None or stored is None:
                return None
            _restore(getattr(result.set_config, section), getattr(stored.config, section), hidden)
        elif kind == "set_module_config":
            section = result.set_module_config.WhichOneof("payload_variant")
            hidden = REDACTED_MODULES.get(section or "", ())
            if not hidden:
                return result
            stored = self._stored.get(section or "")
            if section is None or stored is None:
                return None
            _restore(
                getattr(result.set_module_config, section),
                getattr(stored.moduleConfig, section),
                hidden,
            )
            if section == "mqtt":
                result.set_module_config.mqtt.proxy_to_client_enabled = (
                    stored.moduleConfig.mqtt.proxy_to_client_enabled
                )
        return result


def _restore(target: object, stored: object, names: tuple[str, ...]) -> None:
    for name in names:
        if not getattr(target, name):
            setattr(target, name, getattr(stored, name))


def encode_administration(own_node: int, packet_id: int, message: admin_pb2.AdminMessage) -> bytes:
    """Address one write to the connected radio itself. It is never sent over the mesh."""
    packet = mesh_pb2.MeshPacket(id=packet_id, to=own_node, want_ack=True)
    packet.decoded.portnum = portnums_pb2.ADMIN_APP
    packet.decoded.payload = message.SerializeToString()
    return encode_packet(packet)
