"""Fictional replies to a name request that the connected radio sends over the mesh."""

from collections.abc import Callable

import pytest
from bunnyui.domain.owner_management import OwnerQualification
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.remote_owner import RemoteOwnerExchange

NODE, TARGET = 0xABB00011, 0xABB00022
KEY, TARGET_KEY, OTHER_KEY = bytes(range(32)), b"t" * 32, b"o" * 32
FIRMWARE = "2.8.3.65961e2"
TESTED = frozenset({OwnerQualification("mesh", mesh_pb2.PORTDUINO, FIRMWARE, 0)})
OWNER = mesh_pb2.User(id=f"!{TARGET:08x}", long_name="Ridge", short_name="R", public_key=TARGET_KEY)
Message = admin_pb2.AdminMessage | mesh_pb2.Routing
DONE = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)


def exchange(revision: str | None = None, name: str | None = None) -> RemoteOwnerExchange:
    return RemoteOwnerExchange(
        NODE,
        TARGET,
        TARGET_KEY,
        TESTED,
        revision_key=KEY,
        expected_revision=revision,
        long_name=name,
    )


def sent(request: bytes) -> tuple[mesh_pb2.MeshPacket, admin_pb2.AdminMessage]:
    packet = mesh_pb2.ToRadio.FromString(request).packet
    assert packet.to == TARGET and packet.want_ack and packet.decoded.want_response
    # The connected radio compares this key with its own record before it sends.
    assert packet.pki_encrypted and packet.public_key == TARGET_KEY
    return packet, admin_pb2.AdminMessage.FromString(packet.decoded.payload)


def reply(request: bytes, message: Message, sender: int = TARGET) -> mesh_pb2.FromRadio:
    frame = mesh_pb2.FromRadio()
    packet = frame.packet
    packet.to = NODE
    setattr(packet, "from", sender)
    packet.decoded.request_id = sent(request)[0].id
    packet.decoded.payload = message.SerializeToString()
    if isinstance(message, mesh_pb2.Routing):
        packet.decoded.portnum = portnums_pb2.ROUTING_APP
    else:
        packet.decoded.portnum = portnums_pb2.ADMIN_APP
        packet.pki_encrypted, packet.public_key = True, TARGET_KEY
    if sender == TARGET:
        packet.rx_rssi, packet.transport_mechanism = -90, mesh_pb2.MeshPacket.TRANSPORT_LORA
    return frame


def metadata(firmware: str = FIRMWARE) -> admin_pb2.AdminMessage:
    found = admin_pb2.AdminMessage(session_passkey=b"earlier.")
    found.get_device_metadata_response.firmware_version = firmware
    found.get_device_metadata_response.hw_model = mesh_pb2.PORTDUINO
    found.get_device_metadata_response.role = config_pb2.Config.DeviceConfig.CLIENT
    return found


def owner(name: str = "Ridge", passkey: bytes = b"session.") -> admin_pb2.AdminMessage:
    found = admin_pb2.AdminMessage(get_owner_response=OWNER, session_passkey=passkey)
    found.get_owner_response.long_name = name
    return found


def read(firmware: str = FIRMWARE) -> RemoteOwnerExchange:
    op = exchange()
    first = op.start()
    assert sent(first)[1].get_device_metadata_request
    (second,) = op.receive(reply(first, metadata(firmware)))
    assert sent(second)[1].get_owner_request
    assert op.receive(reply(second, owner())) == () and not op.write_started
    return op


def writing() -> tuple[RemoteOwnerExchange, bytes]:
    seen = read().result
    assert seen and (seen.state, seen.value, seen.code) == ("read", "Ridge", None)
    op = exchange(seen.revision, "Summit")
    (write,) = op.receive(reply(op.start(), owner()))
    assert op.write_started
    return op, write


@pytest.mark.parametrize("reported", ["Summit", "Ridge"])
def test_a_change_carries_the_session_and_needs_a_readback(reported: str) -> None:
    op, write = writing()
    admin = sent(write)[1]
    assert admin.session_passkey == b"session."
    assert (admin.set_owner.long_name, admin.set_owner.short_name) == ("Summit", "R")
    # The connected radio reports its own transmission. That says nothing about the target.
    assert op.receive(reply(write, DONE, sender=NODE)) == () and op.result is None
    (check,) = op.receive(reply(write, DONE))
    assert sent(check)[1].get_owner_request and op.result is None
    assert op.receive(reply(check, owner(reported))) == ()
    assert op.result and op.result.value == reported
    assert op.result.state == ("verified" if reported == "Summit" else "mismatch")


def forged_key(packet: mesh_pb2.MeshPacket) -> None:
    packet.public_key = OTHER_KEY


def unproven(packet: mesh_pb2.MeshPacket) -> None:
    packet.pki_encrypted = False


def other_radio(packet: mesh_pb2.MeshPacket) -> None:
    setattr(packet, "from", 0xABB00033)


def earlier_request(packet: mesh_pb2.MeshPacket) -> None:
    packet.decoded.request_id ^= 1


@pytest.mark.parametrize("change", [forged_key, unproven, other_radio, earlier_request])
def test_a_reply_without_the_targets_proof_is_ignored(
    change: Callable[[mesh_pb2.MeshPacket], None],
) -> None:
    op = exchange()
    first = op.start()
    frame = reply(first, metadata())
    change(frame.packet)
    assert op.receive(frame) == () and op.result is None
    assert op.receive(reply(first, metadata()))


@pytest.mark.parametrize("written", [False, True])
def test_a_reply_through_mqtt_ends_the_exchange(written: bool) -> None:
    if written:
        op, write = writing()
        (request,) = op.receive(reply(write, DONE))
        frame = reply(request, owner("Summit"))
    else:
        op = exchange()
        frame = reply(op.start(), metadata())
    frame.packet.via_mqtt = True
    assert op.receive(frame) == ()
    assert op.result and op.result.code == "owner_remote_mqtt"
    assert op.result.state == ("unknown" if written else "rejected")


@pytest.mark.parametrize(
    ("reason", "sender", "code"),
    [
        ("ADMIN_PUBLIC_KEY_UNAUTHORIZED", TARGET, "owner_remote_unauthorized"),
        ("ADMIN_BAD_SESSION_KEY", TARGET, "owner_remote_unauthorized"),
        ("PKI_FAILED", NODE, "owner_remote_key_mismatch"),
        ("MAX_RETRANSMIT", NODE, "owner_remote_silent"),
        ("BAD_REQUEST", TARGET, "radio_refused"),
    ],
)
def test_every_refusal_has_its_own_reason(reason: str, sender: int, code: str) -> None:
    refused = mesh_pb2.Routing(error_reason=reason)
    op = exchange()
    op.receive(reply(op.start(), refused, sender))
    assert op.result and (op.result.state, op.result.code) == ("rejected", code)
    # Nobody proves a routing report, so after a write it cannot rule out the change.
    op, request = writing()
    checks = 0
    while following := op.receive(reply(request, refused, sender)):
        (request,) = following
        checks += 1
        assert sent(request)[1].get_owner_request
    assert op.result and (op.result.state, op.result.code) == ("unknown", code)
    # A target that restarts can miss a check, so silence alone repeats that read.
    assert checks == (3 if code == "owner_remote_silent" else 0)


def test_a_check_that_the_restart_swallowed_is_repeated() -> None:
    op, write = writing()
    (check,) = op.receive(reply(write, DONE))
    silent = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.MAX_RETRANSMIT)
    (again,) = op.receive(reply(check, silent, sender=NODE))
    op.receive(reply(again, owner("Summit")))
    assert op.result and (op.result.state, op.result.value) == ("verified", "Summit")


def test_an_untested_target_can_only_be_read() -> None:
    seen = read("2.7.0.0000000").result
    assert seen and (seen.state, seen.value) == ("read", "Ridge")
    assert seen.code == "owner_setting_read_only"


def test_a_name_that_changed_since_the_read_is_not_overwritten() -> None:
    seen = read().result
    assert seen
    op = exchange(seen.revision, "Summit")
    assert op.receive(reply(op.start(), owner("Newer"))) == ()
    assert op.result and op.result.code == "owner_changed" and not op.write_started
