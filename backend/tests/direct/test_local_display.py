"""Fictional responses to the display timeout reader and writer. Nothing opens a radio link."""

from unittest.mock import Mock

import pytest
from bunnyui.domain.display_timeouts import ALWAYS_ON, MAX_DISPLAY_SECONDS, valid_display_timeout
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2
from bunnyui_meshtastic.local_display import LocalDisplayExchange

from backend.tests.direct.test_local_owner import KEY, NODE, response

Display = config_pb2.Config.DisplayConfig
SECTION = Display(screen_on_secs=600, flip_screen=True, use_12h_clock=True)
# Future firmware may add another setting. It must survive the full-section setter.
SECTION.MergeFromString(b"\xa0\x06\x07")
ACCEPTED = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)


def report(section: Display) -> admin_pb2.AdminMessage:
    message = admin_pb2.AdminMessage()
    message.get_config_response.display.CopyFrom(section)
    return message


def snapshot() -> str:
    read = LocalDisplayExchange(NODE, revision_key=KEY)
    request = read.start()
    sent = admin_pb2.AdminMessage.FromString(
        mesh_pb2.ToRadio.FromString(request).packet.decoded.payload
    )
    assert sent.get_config_request == admin_pb2.AdminMessage.ConfigType.DISPLAY_CONFIG
    # The answer to another section is no reading of this one.
    other = admin_pb2.AdminMessage()
    other.get_config_response.lora.hop_limit = 3
    assert read.receive(response(request, other)) == () and read.result is None
    assert read.receive(response(request, report(SECTION))) == ()
    assert read.result and (read.result.state, read.result.value) == ("read", 600)
    assert read.result.revision
    return read.result.revision


def changed(seconds: int) -> tuple[LocalDisplayExchange, Display]:
    edit = LocalDisplayExchange(NODE, revision_key=KEY, expected_revision=snapshot(), value=seconds)
    first = edit.start()
    (write,) = edit.receive(response(first, report(SECTION)))
    got = admin_pb2.AdminMessage.FromString(
        mesh_pb2.ToRadio.FromString(write).packet.decoded.payload
    )
    expected = Display()
    expected.CopyFrom(SECTION)
    expected.screen_on_secs = seconds
    assert got.set_config.display == expected
    assert got.set_config.display.SerializeToString().endswith(b"\xa0\x06\x07")
    assert edit.write_started and edit.result is None
    # A value from before the restart settles nothing.
    assert edit.receive(response(write, report(expected))) == () and edit.result is None
    assert edit.receive(response(write, ACCEPTED)) == ()
    assert edit.result and edit.result.state == "restarting" and edit.result.section
    return edit, expected


@pytest.mark.parametrize("seconds", [0, 45, MAX_DISPLAY_SECONDS, ALWAYS_ON])
def test_a_change_keeps_every_other_field_and_waits_for_the_restart(
    seconds: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit, expected = changed(seconds)
    assert edit.result
    check = LocalDisplayExchange(
        NODE, revision_key=b"n" * 32, value=seconds, expected_section=edit.result.section
    )
    answer = response(check.start(), report(expected))
    constructor = Mock(wraps=Display)
    monkeypatch.setattr(config_pb2.Config, "DisplayConfig", constructor)
    assert check.receive(answer) == ()
    constructor.assert_not_called()
    assert check.result and (check.result.state, check.result.value) == ("verified", seconds)
    assert not check.write_started


@pytest.mark.parametrize("flip", [True, False])
def test_always_on_is_kept_when_the_radio_shortens_it(flip: bool) -> None:
    edit, reported = changed(ALWAYS_ON)
    assert edit.result
    reported.screen_on_secs, reported.flip_screen = MAX_DISPLAY_SECONDS, flip
    check = LocalDisplayExchange(
        NODE, revision_key=KEY, value=ALWAYS_ON, expected_section=edit.result.section
    )
    check.receive(response(check.start(), report(reported)))
    # Any other difference is still reported, with the value that the radio really holds.
    state = "verified" if flip else "mismatch"
    assert check.result and (check.result.state, check.result.value) == (state, MAX_DISPLAY_SECONDS)


@pytest.mark.parametrize("field", ["screen_on_secs", "flip_screen"])
def test_any_difference_after_the_restart_is_reported(field: str) -> None:
    edit, reported = changed(45)
    assert edit.result
    reported.ClearField(field)  # pyright: ignore[reportArgumentType]
    check = LocalDisplayExchange(
        NODE, revision_key=KEY, value=45, expected_section=edit.result.section
    )
    check.receive(response(check.start(), report(reported)))
    assert check.result and check.result.state == "mismatch"
    assert check.result.value == reported.screen_on_secs


def test_a_stale_reading_and_a_refusal_never_look_saved() -> None:
    revision = snapshot()
    newer = Display()
    newer.CopyFrom(SECTION)
    newer.flip_screen = False
    for key, section in [(KEY, newer), (b"x" * 32, SECTION)]:
        edit = LocalDisplayExchange(NODE, revision_key=key, expected_revision=revision, value=45)
        assert edit.receive(response(edit.start(), report(section))) == ()
        assert edit.result and edit.result.code == "owner_changed" and not edit.write_started
    edit = LocalDisplayExchange(NODE, revision_key=KEY, expected_revision=revision, value=45)
    (write,) = edit.receive(response(edit.start(), report(SECTION)))
    refused = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NOT_AUTHORIZED)
    assert edit.receive(response(write, refused)) == ()
    assert edit.result and (edit.result.state, edit.result.code) == ("unknown", "radio_refused")


@pytest.mark.parametrize(
    ("seconds", "valid"),
    [
        (-1, False),
        (0, True),
        (1, True),
        (MAX_DISPLAY_SECONDS, True),
        (MAX_DISPLAY_SECONDS + 1, False),
        (ALWAYS_ON - 1, False),
        (ALWAYS_ON, True),
        (ALWAYS_ON + 1, False),
    ],
)
def test_limits_and_special_values(seconds: int, valid: bool) -> None:
    assert valid_display_timeout(seconds) is valid
    if not valid:
        with pytest.raises(ValueError, match="invalid_display_timeout"):
            LocalDisplayExchange(NODE, revision_key=KEY, expected_revision="0" * 64, value=seconds)


def test_a_change_needs_a_reading_and_a_check_needs_a_value() -> None:
    with pytest.raises(ValueError, match="invalid_owner_revision"):
        LocalDisplayExchange(NODE, revision_key=KEY, value=45)
    with pytest.raises(ValueError, match="invalid_owner_action"):
        LocalDisplayExchange(NODE, revision_key=KEY, expected_section="0" * 64)
