"""One connection to the disposable meshtasticd on loopback, for the settings exchanges."""

import time
from collections.abc import Callable, Iterator

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.generated.meshtastic import config_pb2, mesh_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame
from capture import connect


class LocalLink:
    def __init__(self) -> None:
        self._link = connect(time.monotonic() + 20)
        self._decoder = FrameDecoder()
        self.node = 0
        self.public_key = b""
        firmware, board, role, nonce = "", None, None, 987765
        self.send(mesh_pb2.ToRadio(want_config_id=nonce).SerializeToString())
        for message in self.messages():
            if message.HasField("my_info"):
                self.node = message.my_info.my_node_num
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

    def __enter__(self) -> LocalLink:
        return self

    def __exit__(self, *_: object) -> None:
        self._link.close()

    def send(self, body: bytes) -> None:
        self._link.sendall(frame(body))

    def messages(self, seconds: float = 15) -> Iterator[mesh_pb2.FromRadio]:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                chunk = self._link.recv(4096)
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError("The simulator disconnected")
            for body in self._decoder.feed(chunk):
                yield mesh_pb2.FromRadio.FromString(body)
        raise TimeoutError("The simulator did not respond")

    def exchange(
        self,
        op: LocalExchange,
        seen: Callable[[mesh_pb2.FromRadio], None] = lambda _: None,
    ) -> ExchangeResult:
        self.send(op.start())
        for message in self.messages():
            if message.packet.decoded.request_id == op.pending_id:
                seen(message)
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
