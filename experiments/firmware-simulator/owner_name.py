"""Check the production name exchange with one disposable meshtasticd on loopback."""

import secrets
import socket
import time
from collections.abc import Iterator

from bunnyui_meshtastic.command_wire import encode_packet
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_owner import LocalOwnerExchange, OwnerResult
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame
from capture import connect


def messages(link: socket.socket, decoder: FrameDecoder) -> Iterator[mesh_pb2.FromRadio]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            chunk = link.recv(4096)
        except TimeoutError:
            continue
        if not chunk:
            raise ConnectionError("The simulator disconnected")
        for body in decoder.feed(chunk):
            yield mesh_pb2.FromRadio.FromString(body)
    raise TimeoutError("The simulator did not respond")


def run() -> None:
    with connect(time.monotonic() + 20) as link:
        decoder = FrameDecoder()
        nonce = 987765
        link.sendall(frame(mesh_pb2.ToRadio(want_config_id=nonce).SerializeToString()))
        node = 0
        firmware = ""
        board = None
        role = None
        public_key = b""
        for message in messages(link, decoder):
            if message.HasField("my_info"):
                node = message.my_info.my_node_num
            elif message.HasField("metadata"):
                firmware = message.metadata.firmware_version
                board = message.metadata.hw_model
            elif message.HasField("config") and message.config.HasField("device"):
                role = message.config.device.role
            elif message.HasField("node_info") and message.node_info.num == node:
                public_key = message.node_info.user.public_key
            elif message.config_complete_id == nonce:
                break
        assert node and firmware == "2.8.3.65961e2" and len(public_key) == 32
        assert board == mesh_pb2.PORTDUINO and role == config_pb2.Config.DeviceConfig.CLIENT
        secret = secrets.token_bytes(32)
        reported = mesh_pb2.User()

        def exchange(op: LocalOwnerExchange) -> OwnerResult:
            link.sendall(frame(op.start()))
            for message in messages(link, decoder):
                packet = message.packet
                if (
                    packet.decoded.portnum == portnums_pb2.ADMIN_APP
                    and packet.decoded.request_id == op.pending_id
                ):
                    admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
                    if admin.HasField("get_owner_response"):
                        reported.CopyFrom(admin.get_owner_response)
                for body in op.receive(message):
                    link.sendall(frame(body))
                if op.result is not None:
                    return op.result
            raise AssertionError("Missing name result")

        def read() -> OwnerResult:
            return exchange(
                LocalOwnerExchange(node, "read", revision_key=secret, local_public_key=public_key)
            )

        def change(snapshot: OwnerResult, name: str) -> OwnerResult:
            return exchange(
                LocalOwnerExchange(
                    node,
                    "rename",
                    revision_key=secret,
                    local_public_key=public_key,
                    expected_revision=snapshot.revision,
                    long_name=name,
                )
            )

        original = read()
        assert original.state == "read" and original.long_name
        if original.code == "owner_name_read_only":
            blocked = change(original, "Fictional Meadow")
            assert blocked.state == "rejected" and blocked.code == original.code
            # Fresh firmware can generate its key after initially populating the owner ID.
            # Seed the second fixture case by explicitly accepting the simulator's ID normalization.
            # This packet only exists in this isolated test. The native editor refused it above.
            packet = mesh_pb2.MeshPacket(
                id=secrets.randbelow(0xFFFFFFFF) + 1, to=node, want_ack=True
            )
            packet.decoded.portnum = portnums_pb2.ADMIN_APP
            packet.decoded.payload = admin_pb2.AdminMessage(set_owner=reported).SerializeToString()
            link.sendall(frame(encode_packet(packet)))
            for message in messages(link, decoder):
                ack = message.packet.decoded
                if ack.portnum == portnums_pb2.ROUTING_APP and ack.request_id == packet.id:
                    assert (
                        mesh_pb2.Routing.FromString(ack.payload).error_reason
                        == mesh_pb2.Routing.NONE
                    )
                    break
        baseline = read()
        assert (
            baseline.state == "read"
            and baseline.code is None
            and baseline.long_name == original.long_name
        )
        edited = change(baseline, "Fictional Meadow")
        assert edited.state == "verified" and edited.long_name == "Fictional Meadow", edited.state
        restored = change(edited, original.long_name)
        assert restored.state == "verified" and restored.revision == baseline.revision
    print("Verified the simulated radio rename and restored its complete baseline owner record.")


if __name__ == "__main__":
    run()
