"""Check the production name exchange with one disposable meshtasticd on loopback."""

import secrets

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.command_wire import encode_packet
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from local_link import LocalLink


def run() -> None:
    with LocalLink() as link:
        secret = secrets.token_bytes(32)
        reported = mesh_pb2.User()

        def keep(message: mesh_pb2.FromRadio) -> None:
            if message.packet.decoded.portnum == portnums_pb2.ADMIN_APP:
                admin = admin_pb2.AdminMessage.FromString(message.packet.decoded.payload)
                if admin.HasField("get_owner_response"):
                    reported.CopyFrom(admin.get_owner_response)

        def read() -> ExchangeResult:
            return link.exchange(
                LocalOwnerExchange(
                    link.node, "read", revision_key=secret, local_public_key=link.public_key
                ),
                keep,
            )

        def change(snapshot: ExchangeResult, name: object) -> ExchangeResult:
            return link.exchange(
                LocalOwnerExchange(
                    link.node,
                    "rename",
                    revision_key=secret,
                    local_public_key=link.public_key,
                    expected_revision=snapshot.revision,
                    long_name=str(name),
                ),
                keep,
            )

        original = read()
        assert original.state == "read" and original.value
        if original.code == "owner_name_read_only":
            blocked = change(original, "Fictional Meadow")
            assert blocked.state == "rejected" and blocked.code == original.code
            # Fresh firmware can generate its key after initially populating the owner ID.
            # Seed the second fixture case by explicitly accepting the simulator's ID normalization.
            # This packet only exists in this isolated test. The native editor refused it above.
            packet = mesh_pb2.MeshPacket(
                id=secrets.randbelow(0xFFFFFFFF) + 1, to=link.node, want_ack=True
            )
            packet.decoded.portnum = portnums_pb2.ADMIN_APP
            packet.decoded.payload = admin_pb2.AdminMessage(set_owner=reported).SerializeToString()
            link.send(encode_packet(packet))
            for message in link.messages():
                ack = message.packet.decoded
                if ack.portnum == portnums_pb2.ROUTING_APP and ack.request_id == packet.id:
                    assert (
                        mesh_pb2.Routing.FromString(ack.payload).error_reason
                        == mesh_pb2.Routing.NONE
                    )
                    break
        baseline = read()
        assert (
            baseline.state == "read" and baseline.code is None and baseline.value == original.value
        )
        edited = change(baseline, "Fictional Meadow")
        assert edited.state == "verified" and edited.value == "Fictional Meadow", edited.state
        restored = change(edited, original.value)
        assert restored.state == "verified" and restored.revision == baseline.revision
    print("Verified the simulated radio rename and restored its complete baseline owner record.")


if __name__ == "__main__":
    run()
