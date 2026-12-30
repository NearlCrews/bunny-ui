"""Fictional responses to the local name reader and writer. Nothing opens a radio link."""

import pytest
from bunnyui.domain.radio_names import valid_owner_name
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_owner import LocalOwnerExchange

NODE = 0xABB00011
KEY = bytes(range(32))
OWNER = mesh_pb2.User(id=f"!{NODE:08x}", long_name="Meadow", short_name="M", is_licensed=True)
# Future firmware may add another setting. It must survive the full-record setter.
OWNER.MergeFromString(b"\xa0\x06\x07")


def response(
    request: bytes, message: admin_pb2.AdminMessage | mesh_pb2.Routing
) -> mesh_pb2.FromRadio:
    outgoing = mesh_pb2.ToRadio.FromString(request).packet
    assert outgoing.to == NODE
    frame = mesh_pb2.FromRadio()
    frame.packet.to = NODE
    setattr(frame.packet, "from", NODE)
    frame.packet.decoded.request_id = outgoing.id
    frame.packet.decoded.portnum = (
        portnums_pb2.ADMIN_APP
        if isinstance(message, admin_pb2.AdminMessage)
        else portnums_pb2.ROUTING_APP
    )
    frame.packet.decoded.payload = message.SerializeToString()
    return frame


def snapshot() -> str:
    read = LocalOwnerExchange(NODE, "read", revision_key=KEY)
    assert (
        read.receive(response(read.start(), admin_pb2.AdminMessage(get_owner_response=OWNER))) == ()
    )
    assert read.result and read.result.state == "read" and read.result.revision
    return read.result.revision


@pytest.mark.parametrize("matched", [True, False])
def test_rename_requires_a_new_target_read_and_preserves_other_fields(matched: bool) -> None:
    edit = LocalOwnerExchange(
        NODE, "rename", revision_key=KEY, expected_revision=snapshot(), long_name="Pine"
    )
    first = edit.start()
    report = admin_pb2.AdminMessage(get_owner_response=OWNER)
    wrong = response(first, report)
    wrong.packet.via_mqtt = True
    assert edit.receive(wrong) == () and not edit.write_started
    (write,) = edit.receive(response(first, report))
    got = admin_pb2.AdminMessage.FromString(
        mesh_pb2.ToRadio.FromString(write).packet.decoded.payload
    )
    expected = mesh_pb2.User()
    expected.CopyFrom(OWNER)
    expected.long_name = "Pine"
    assert got.set_owner == expected
    assert edit.write_started and edit.result is None
    assert edit.receive(response(first, report)) == ()
    (reread,) = edit.receive(response(write, mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)))
    assert edit.result is None
    if matched:
        report.get_owner_response.CopyFrom(expected)
    assert edit.receive(response(reread, report)) == ()
    assert edit.result and edit.result.state == ("verified" if matched else "mismatch")
    assert edit.receive(response(reread, report)) == ()


@pytest.mark.parametrize("over_air", [True, False])
def test_only_local_frames_can_advance_each_phase(over_air: bool) -> None:
    edit = LocalOwnerExchange(
        NODE, "rename", revision_key=KEY, expected_revision=snapshot(), long_name="Pine"
    )
    owner = admin_pb2.AdminMessage(get_owner_response=OWNER)
    read = edit.start()
    ack = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)
    for stage, message in enumerate((owner, ack, owner)):
        if stage == 2:
            owner.get_owner_response.long_name = "Pine"
        external = response(read, message)
        if over_air:
            external.packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_LORA
        else:
            external.packet.rx_rssi = -80
        assert edit.receive(external) == ()
        assert edit.result is None and edit.write_started == (stage > 0)
        outgoing = edit.receive(response(read, message))
        if stage < 2:
            (read,) = outgoing
    assert edit.result and edit.result.state == "verified"


def test_stale_revision_and_session_change_never_emit_a_write() -> None:
    revision = snapshot()
    for key, name in [(KEY, "Newer name"), (b"x" * 32, "Meadow")]:
        edit = LocalOwnerExchange(
            NODE, "rename", revision_key=key, expected_revision=revision, long_name="Pine"
        )
        report = admin_pb2.AdminMessage(get_owner_response=OWNER)
        report.get_owner_response.long_name = name
        assert edit.receive(response(edit.start(), report)) == ()
        assert edit.result and edit.result.code == "owner_changed" and not edit.write_started


@pytest.mark.parametrize(
    ("name", "valid"),
    [("é" * 12, True), ("é" * 13, False), ("a\x00b", False), ("   ", False), ("\ud800", False)],
)
def test_owner_name_utf8_limits(name: str, valid: bool) -> None:
    assert valid_owner_name(name) is valid


@pytest.mark.parametrize("other_key", [bytes(range(1, 33)), b""])
def test_owner_record_must_match_the_key_from_this_radios_handshake(other_key: bytes) -> None:
    read = LocalOwnerExchange(NODE, "read", revision_key=KEY, local_public_key=KEY)
    reported = mesh_pb2.User(id=f"!{NODE:08x}", long_name="Different radio", public_key=other_key)
    assert not read.receive(
        response(read.start(), admin_pb2.AdminMessage(get_owner_response=reported))
    )
    assert read.result and read.result.code == "owner_identity_mismatch" and not read.write_started


def test_firmware_normalization_of_legacy_owner_id_is_read_only() -> None:
    report = admin_pb2.AdminMessage(
        get_owner_response=mesh_pb2.User(id="!10000001", long_name="Meadow", public_key=KEY)
    )
    read = LocalOwnerExchange(NODE, "read", revision_key=KEY, local_public_key=KEY)
    assert not read.receive(response(read.start(), report))
    assert (
        read.result and read.result.state == "read" and read.result.code == "owner_name_read_only"
    )
    edit = LocalOwnerExchange(
        NODE,
        "rename",
        revision_key=KEY,
        local_public_key=KEY,
        expected_revision=read.result.revision,
        long_name="New name",
    )
    assert not edit.receive(response(edit.start(), report))
    assert edit.result and edit.result.code == "owner_name_read_only" and not edit.write_started
