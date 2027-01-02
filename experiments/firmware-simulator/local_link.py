"""One connection to the disposable meshtasticd on loopback, for the settings exchanges."""

import secrets
import time
from collections.abc import Iterator
from typing import Self

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.command_wire import encode_packet
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame
from capture import connect


class LocalLink:
    def __init__(self, port: int = 4403) -> None:
        self._link = connect(time.monotonic() + 20, port)
        self._decoder = FrameDecoder()
        self.node = self.starts = 0
        self.public_key = b""
        firmware, board, role, nonce = "", None, None, 987765
        self.send(mesh_pb2.ToRadio(want_config_id=nonce).SerializeToString())
        for message in self.messages():
            if message.HasField("my_info"):
                self.node = message.my_info.my_node_num
                self.starts = message.my_info.reboot_count
            elif message.HasField("metadata"):
                firmware = message.metadata.firmware_version
                board = message.metadata.hw_model
            elif message.HasField("config") and message.config.HasField("device"):
                role = message.config.device.role
            elif message.HasField("node_info") and message.node_info.num == self.node:
                self.public_key = message.node_info.user.public_key
            elif message.config_complete_id == nonce:
                break
        assert self.node and firmware == "2.8.3.65961e2" and len(self.public_key) == 32
        assert board == mesh_pb2.PORTDUINO and role == config_pb2.Config.DeviceConfig.CLIENT

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._link.close()

    def send(self, body: bytes) -> None:
        self._link.sendall(frame(body))

    def tell(self, admin: admin_pb2.AdminMessage) -> int:
        """Prepare this fixture with a request that BunnyUI itself does not offer."""
        packet = mesh_pb2.MeshPacket(
            id=secrets.randbelow(0xFFFFFFFF) + 1, to=self.node, want_ack=True
        )
        packet.decoded.portnum = portnums_pb2.ADMIN_APP
        packet.decoded.want_response = True
        packet.decoded.payload = admin.SerializeToString()
        self.send(encode_packet(packet))
        return packet.id

    def ask(self, admin: admin_pb2.AdminMessage) -> admin_pb2.AdminMessage:
        request = self.tell(admin)
        for message in self.messages():
            data = message.packet.decoded
            if data.portnum == portnums_pb2.ADMIN_APP and data.request_id == request:
                return admin_pb2.AdminMessage.FromString(data.payload)
        raise AssertionError("Missing answer")

    def accept_owner(self) -> None:
        """Send back the owner record that the radio reports, which makes it correct the ID.

        Fresh firmware can generate its key after it first fills in the owner ID. BunnyUI refuses
        to edit such a record.
        """
        read = admin_pb2.AdminMessage(get_owner_request=True)
        owner = self.ask(read).get_owner_response
        self.tell(admin_pb2.AdminMessage(set_owner=owner))
        assert self.ask(read).get_owner_response.id == f"!{self.node:08x}"

    def waiting(self, seconds: float = 1) -> list[mesh_pb2.FromRadio]:
        """Return what arrives within this time, or nothing."""
        self._link.settimeout(seconds)
        try:
            chunk = self._link.recv(4096)
        except TimeoutError:
            return []
        if not chunk:
            raise ConnectionError("The simulator disconnected")
        return [mesh_pb2.FromRadio.FromString(body) for body in self._decoder.feed(chunk)]

    def messages(self, seconds: float = 15) -> Iterator[mesh_pb2.FromRadio]:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            yield from self.waiting()
        raise TimeoutError("The simulator did not respond")

    def exchange(self, op: LocalExchange) -> ExchangeResult:
        self.send(op.start())
        for message in self.messages():
            for body in op.receive(message):
                self.send(body)
            if op.result is not None:
                return op.result
        raise AssertionError("Missing result")

    def restarts(self) -> None:
        """Wait until the firmware ends this connection to restart."""
        try:
            for message in self.messages(20):
                if message.rebooted:
                    return
        except ConnectionError:
            return
        raise AssertionError("The simulator did not restart")
