"""The frames of a name read and a name change, without a radio or a database."""

import pytest
from bunnyui.domain.radio_names import valid_meshcore_name
from bunnyui_meshcore.local_name import CompanionNameExchange, RepeaterNameExchange

from backend.tests.meshcore.test_codec import LOCAL, PEER, self_info

KEY = b"k" * 32
APP_START = b"\x01\x03      BunnyUI"
OK, ERROR = b"\x00", b"\x01\x06"
PUSH = b"\x88\x14\xa5" + b"opaque"


def read(name: bytes = b"Base") -> CompanionNameExchange:
    op = CompanionNameExchange(LOCAL, revision_key=KEY)
    assert op.start() == APP_START
    assert op.receive(self_info(name=name)) == ()
    return op


def rename(name: str = "Hilltop") -> CompanionNameExchange:
    seen = read().result
    assert seen and seen.state == "read" and seen.value == "Base"
    op = CompanionNameExchange(LOCAL, revision_key=KEY, expected_revision=seen.revision, name=name)
    op.start()
    return op


def test_a_change_is_verified_only_by_a_second_read() -> None:
    op = rename()
    # Pushes and replies that nothing asked for settle nothing.
    assert op.receive(PUSH) == op.receive(OK) == () and not op.write_started
    assert op.receive(self_info()) == (b"\x08Hilltop",) and op.write_started
    assert op.receive(self_info(name=b"Hilltop")) == () and op.result is None
    assert op.receive(OK) == (APP_START,) and op.result is None
    assert op.receive(PUSH) == op.receive(OK) == () and op.result is None
    assert op.receive(self_info(name=b"Hilltop")) == ()
    assert op.result and (op.result.state, op.result.value) == ("verified", "Hilltop")
    assert op.receive(self_info(name=b"Later")) == () and op.result.value == "Hilltop"


def test_a_saved_name_that_differs_is_a_mismatch() -> None:
    op = rename()
    op.receive(self_info())
    op.receive(OK)
    op.receive(self_info(name=b"Hill"))
    assert op.result and (op.result.state, op.result.value) == ("mismatch", "Hill")


@pytest.mark.parametrize(
    ("replies", "state", "code", "written"),
    [
        ([self_info(name=b"Other")], "rejected", "owner_changed", False),
        ([self_info(key=PEER)], "rejected", "owner_identity_mismatch", False),
        ([ERROR], "rejected", "radio_refused", False),
        ([self_info(), ERROR], "rejected", "radio_refused", True),
        ([self_info(), OK, ERROR], "unknown", "owner_outcome_unknown", True),
        ([self_info(), OK, self_info(key=PEER)], "unknown", "owner_identity_mismatch", True),
    ],
)
def test_every_other_answer_ends_without_success(
    replies: list[bytes], state: str, code: str, written: bool
) -> None:
    op = rename()
    for reply in replies:
        op.receive(reply)
    assert op.result and (op.result.state, op.result.code) == (state, code)
    assert op.write_started is written


def test_an_unusable_saved_name_is_shown_and_can_be_replaced() -> None:
    seen = read(b"Hill\xff\x07").result
    assert seen and seen.value == "Hill\ufffd\ufffd"
    again = read(b"Hill\xfe\x07").result
    # The two names look the same, but only one of them was read.
    assert again and again.value == seen.value and again.revision != seen.revision


@pytest.mark.parametrize(
    ("name", "valid"),
    [("A" * 31, True), ("A" * 32, False), ("\U0001f407" * 7, True), (" ", False), ("a\nb", False)],
)
def test_only_a_name_that_the_firmware_keeps_whole_is_sent(name: str, valid: bool) -> None:
    assert valid_meshcore_name(name) is valid
    if not valid:
        with pytest.raises(ValueError, match="invalid_owner_name"):
            rename(name)


def test_a_console_read_needs_the_right_key_and_stays_read_only() -> None:
    op = RepeaterNameExchange(LOCAL, revision_key=KEY)
    assert op.start() == b"get public.key\r"
    for noise in (b"get public.key", b"boot: ok", b"  -> Unknown command", b"  -> > on"):
        assert op.receive(noise) == ()
    assert op.receive(b"  -> > " + LOCAL.upper().encode() + b"\r\n") == (b"get name\r",)
    assert op.receive(b"get name") == ()
    op.receive(b"  -> > Hilltop \r\n")
    assert op.result and (op.result.state, op.result.value) == ("read", "Hilltop ")
    assert op.result.code == "owner_setting_read_only" and not op.write_started


def test_a_console_of_another_repeater_is_refused() -> None:
    op = RepeaterNameExchange(LOCAL, revision_key=KEY)
    op.receive(b"  -> > " + PEER.encode())
    assert op.result and op.result.code == "owner_identity_mismatch"
