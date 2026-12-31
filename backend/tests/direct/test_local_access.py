"""Fictional replies to the settings that can cut off access. Nothing opens a radio link."""

import pytest
from bunnyui.domain.auth import AuthError
from bunnyui.domain.modem_presets import CUSTOM, OFFERED, PRESETS
from bunnyui.domain.owner_management import RadioSetting
from bunnyui.domain.setting_forms import access_note, confirmation, form, refusal, value_text
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2
from bunnyui_meshtastic.local_preset import LocalPresetExchange
from bunnyui_meshtastic.local_restart import RESTART_SECONDS, LocalRestartExchange

from backend.tests.direct.test_local_owner import KEY, NODE, response

LoRa = config_pb2.Config.LoRaConfig
SECTION = LoRa(use_preset=True, modem_preset=LoRa.LONG_FAST, region=LoRa.US, hop_limit=3)
# Future firmware may add another setting. It must survive the full-section setter.
SECTION.MergeFromString(b"\xa0\x06\x07")
ACCEPTED = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)
TARGET, NATIVE = "node-0000", "!0000ab0c"


def lora(section: LoRa) -> admin_pb2.AdminMessage:
    message = admin_pb2.AdminMessage()
    message.get_config_response.lora.CopyFrom(section)
    return message


def sent(request: bytes) -> admin_pb2.AdminMessage:
    return admin_pb2.AdminMessage.FromString(
        mesh_pb2.ToRadio.FromString(request).packet.decoded.payload
    )


def preset(section: LoRa = SECTION) -> LocalPresetExchange:
    op = LocalPresetExchange(NODE, revision_key=KEY)
    first = op.start()
    assert sent(first).get_config_request == admin_pb2.AdminMessage.ConfigType.LORA_CONFIG
    assert op.receive(response(first, lora(section))) == ()
    assert op.result and op.result.state == "read"
    return op


@pytest.mark.parametrize("clamped", [False, True])
def test_a_preset_changes_alone_and_is_read_back(clamped: bool) -> None:
    before = preset().result
    assert before and (before.value, before.code) == (0, None)
    op = LocalPresetExchange(NODE, revision_key=KEY, expected_revision=before.revision, value=4)
    (write,) = op.receive(response(op.start(), lora(SECTION)))
    edited = sent(write).set_config.lora
    expected = LoRa()
    expected.CopyFrom(SECTION)
    expected.modem_preset = LoRa.MEDIUM_FAST
    assert edited == expected and edited.SerializeToString().endswith(b"\xa0\x06\x07")
    (check,) = op.receive(response(write, ACCEPTED))
    # The acknowledgment of the check is no second answer to the change.
    assert op.receive(response(check, ACCEPTED)) == () and op.result is None
    if clamped:
        # The firmware can move a radio to another region instead of refusing.
        edited.region = LoRa.EU_868
    op.receive(response(check, lora(edited)))
    assert op.result and op.result.value == 4
    assert op.result.state == ("mismatch" if clamped else "verified")


@pytest.mark.parametrize(
    ("section", "value"),
    [
        (LoRa(use_preset=False, bandwidth=125, spread_factor=9), CUSTOM),
        (LoRa(use_preset=True, modem_preset=LoRa.LITE_FAST), 10),
        # No change could bring this preset back.
        (LoRa(use_preset=True, modem_preset=LoRa.LONG_TURBO), 9),
    ],
)
def test_a_special_preset_is_never_replaced(section: LoRa, value: int) -> None:
    before = preset(section).result
    assert before and (before.value, before.code) == (value, "owner_preset_read_only")
    op = LocalPresetExchange(NODE, revision_key=KEY, expected_revision=before.revision, value=0)
    assert op.receive(response(op.start(), lora(section))) == ()
    assert op.result and op.result.state == "rejected" and not op.write_started


def test_a_stale_preset_and_an_unlisted_one_send_nothing() -> None:
    op = LocalPresetExchange(NODE, revision_key=KEY, expected_revision="0" * 64, value=4)
    op.receive(response(op.start(), lora(SECTION)))
    assert op.result and op.result.code == "owner_changed" and not op.write_started
    for value in (CUSTOM, 1, 8, 10, 99):
        with pytest.raises(ValueError, match="invalid_modem_preset"):
            LocalPresetExchange(NODE, revision_key=KEY, expected_revision="0" * 64, value=value)


def metadata() -> admin_pb2.AdminMessage:
    message = admin_pb2.AdminMessage()
    message.get_device_metadata_response.firmware_version = "2.8.3.65961e2"
    return message


def starts(count: int, key: bytes = KEY) -> LocalRestartExchange:
    op = LocalRestartExchange(NODE, count, revision_key=key)
    op.receive(response(op.start(), metadata()))
    assert op.result and (op.result.state, op.result.value) == ("read", count)
    return op


@pytest.mark.parametrize(
    ("count", "state"), [(41, "mismatch"), (42, "mismatch"), (43, "verified"), (44, "verified")]
)
def test_only_a_new_start_on_a_later_connection_proves_a_restart(count: int, state: str) -> None:
    before = starts(42).result
    assert before
    op = LocalRestartExchange(
        NODE, 42, revision_key=KEY, expected_revision=before.revision, value=43
    )
    (write,) = op.receive(response(op.start(), metadata()))
    assert sent(write).reboot_seconds == RESTART_SECONDS
    assert op.receive(response(write, ACCEPTED)) == ()
    assert op.result and op.result.state == "restarting"
    check = LocalRestartExchange(
        NODE, count, revision_key=b"n" * 32, value=43, expected_section=op.result.section
    )
    assert check.receive(response(check.start(), metadata())) == ()
    assert check.result and (check.result.state, check.result.value) == (state, count)
    assert not check.write_started


def test_a_radio_without_a_counter_or_with_a_newer_one_is_not_restarted() -> None:
    uncounted = starts(0).result
    assert uncounted and uncounted.code == "owner_restart_uncounted"
    seen = starts(42).result
    assert seen
    for count, revision, code in [
        (0, uncounted.revision, "owner_restart_uncounted"),
        (43, seen.revision, "owner_changed"),
    ]:
        op = LocalRestartExchange(
            NODE, count, revision_key=KEY, expected_revision=revision, value=43
        )
        assert op.receive(response(op.start(), metadata())) == ()
        assert op.result and op.result.code == code and not op.write_started


def test_the_words_name_the_recovery_and_what_to_type() -> None:
    guarded: tuple[tuple[RadioSetting, int], ...] = (("preset", 0), ("restart", 42))
    for setting, value in guarded:
        words = form(setting, TARGET, value, native_id=NATIVE)
        assert words.recovery and words.confirm == confirmation(setting, NATIVE) == "ab0c"
        note = access_note(setting, TARGET, None)
        assert note and words.recovery in note and words.effect in note
    others: tuple[RadioSetting, ...] = ("name", "display", "remote")
    for setting in others:
        assert confirmation(setting, NATIVE) is None
    listed = [(item.value, item.label) for item in form("preset", TARGET, 8).choices]
    assert listed == [(8, "Short Turbo"), *((value, PRESETS[value]) for value in OFFERED)]
    assert [item.value for item in form("restart", TARGET, 42).choices] == [42, 43]
    assert value_text("restart", 1) == "1 start" and value_text("preset", 77) == "Preset 77"


@pytest.mark.parametrize(
    ("setting", "value", "saved", "code"),
    [
        ("preset", 4, 0, None),
        ("preset", 0, 0, "modem_preset_unchanged"),
        ("preset", 8, 0, "invalid_modem_preset"),
        ("preset", "4", 0, "invalid_modem_preset"),
        ("restart", 43, 42, None),
        ("restart", 42, 42, "owner_restart_unchanged"),
        ("restart", 44, 42, "owner_revision_conflict"),
    ],
)
def test_a_value_is_refused_before_it_reaches_a_radio(
    setting: str, value: str | int, saved: int, code: str | None
) -> None:
    assert setting == "preset" or setting == "restart"
    found = refusal(setting, TARGET, value, saved)
    assert (found.code if isinstance(found, AuthError) else None) == code
