"""The words, choices, and limits of each radio setting.

The server owns them, so a new setting adds nothing to the application that a browser loads.
"""

from dataclasses import replace

from bunnyui.domain.auth import AuthError
from bunnyui.domain.display_timeouts import (
    ALWAYS_ON,
    MAX_DISPLAY_SECONDS,
    same_display_timeout,
    valid_display_timeout,
)
from bunnyui.domain.modem_presets import OFFERED, preset_name
from bunnyui.domain.owner_management import RadioSetting, SettingChoice, SettingForm
from bunnyui.domain.radio_names import valid_meshcore_name, valid_owner_name

TIMEOUTS = (0, 15, 30, 60, 300, 600, 900, 1800, 3600, ALWAYS_ON)
_UNITS = ((3600, "hour"), (60, "minute"), (1, "second"))

# Reasons that a screen shows as a sentence. The API uses the same sentences for its refusals.
REASONS = {
    "transmissions_paused": "Sending is paused for this installation.",
    "fixture_source_active": "This installation is showing demonstration data.",
    "permission_denied": "This account no longer has access.",
    "radio_refused": "The radio refused this request.",
    "installation_restored": "This request was made before BunnyUI restored a backup.",
    "owner_connection_unavailable": "The verified local connection is unavailable.",
    "owner_connection_busy": (
        "BunnyUI is reading the state of the connected radio. Try again in a few seconds."
    ),
    # Only receipts that version 0.1.4 saved can still hold this code.
    "owner_connection_in_use": "A phone endpoint or MQTT integration is using this connection.",
    "owner_changed": (
        "The radio's settings changed before this request. Read them and review your edit again."
    ),
    "owner_profile_unqualified": (
        "BunnyUI has not tested this setting with this firmware and connection."
    ),
    "owner_enrollment_required": "Reads and changes need your approval on this connection.",
    "owner_enrollment_revoked": "Access was removed for this connection.",
    "owner_enrollment_mismatch": (
        "The live connection differs from the one allowed for this radio. "
        "Review the connection before allowing access again."
    ),
    "owner_enrollment_conflict": (
        "The connection or its access changed. Review the updated access before trying again."
    ),
    "owner_read_required": "Read this setting from the radio before editing.",
    "owner_revision_conflict": "The saved setting or connection changed. Read it again.",
    "owner_operation_pending": "A previous radio settings request is still in progress.",
    "owner_source_ambiguous": "More than one connection identifies this radio.",
    "owner_name_read_only": (
        "You can read this name. "
        "The radio's firmware would also change its stored ID during a rename."
    ),
    "owner_setting_read_only": "BunnyUI can only read this setting on this radio.",
    "owner_preset_read_only": (
        "BunnyUI can only read this preset. It could not set the radio back to its present "
        "settings after a change."
    ),
    "owner_restart_uncounted": (
        "This radio does not count its starts, so BunnyUI could not confirm a restart."
    ),
    "owner_identity_mismatch": "The reply did not match the connected radio's identity.",
    "owner_readback_mismatch": "The radio returned different settings than expected.",
    "owner_exchange_interrupted": "The local connection was interrupted.",
    "owner_operation_expired": "The request expired.",
    "owner_outcome_unknown": "BunnyUI could not verify the result.",
    "owner_remote_connected": (
        "This radio has its own connection. Use its other settings instead."
    ),
    "owner_remote_key_unknown": "BunnyUI does not know this radio's public key yet.",
    "owner_remote_key_conflict": (
        "BunnyUI has two different public keys for this radio. Review its identity first."
    ),
    "owner_remote_key_mismatch": (
        "The connected radio has a different public key for this radio, or none."
    ),
    "owner_remote_mqtt": (
        "This radio was reached through MQTT. BunnyUI changes settings only over the radio path."
    ),
    "owner_remote_silent": (
        "The radio did not answer. It can be out of reach, or it does not accept requests "
        "from the connected radio."
    ),
    "owner_remote_unauthorized": (
        "The radio does not accept the connected radio as an administrator."
    ),
    "owner_remote_unknown": (
        "The connected radio does not know this radio yet. It needs to hear an announcement first."
    ),
    "owner_remote_unsupported": "The firmware of this radio does not offer this reading.",
}
# Changes that can cut off access need a typed confirmation, which the server checks.
GUARDED = frozenset[RadioSetting]({"preset", "restart"})
# A reading with one of these reasons is complete, but the value cannot be changed.
READ_ONLY = frozenset(
    {
        "owner_name_read_only",
        "owner_setting_read_only",
        "owner_preset_read_only",
        "owner_restart_uncounted",
    }
)


def explain(reason: str | None) -> str | None:
    return None if reason is None else REASONS.get(reason, "No further information is available.")


def _duration(seconds: int) -> str:
    parts: list[str] = []
    for size, unit in _UNITS:
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count:,} {unit}{'' if count == 1 else 's'}")
    return " ".join(parts)


def value_text(setting: RadioSetting, value: str | int, zero: int | None = None) -> str:
    """Say what a saved value means."""
    if isinstance(value, str):
        return value
    if setting == "preset":
        return preset_name(value)
    if setting == "restart":
        return "1 start" if value == 1 else f"{value:,} starts" if value else "Not counted"
    if value == 0:
        return f"Firmware default ({_duration(zero)})" if zero else "Firmware default"
    if value >= MAX_DISPLAY_SECONDS:
        return "As long as possible (about 24 days)"
    return _duration(value)


def is_meshcore(target: str) -> bool:
    return target.startswith("meshcore:")


_FORMS: dict[RadioSetting, SettingForm] = {
    "name": SettingForm(
        label="Long name",
        hint="Use up to 24 UTF-8 bytes. Some letters take more than one byte.",
        saved="Saved long name",
        read="Read name from radio",
        review="Change the radio name?",
        effect=(
            "BunnyUI reads the name back to check the change. "
            "The radio then restarts, and it may announce its new name to the mesh."
        ),
        apply="Apply name change",
        choices=(),
        recovery=None,
        confirm=None,
    ),
    "display": SettingForm(
        label="Turn the display off after",
        hint="A new timeout restarts the radio.",
        saved="Saved display timeout",
        read="Read timeout from radio",
        review="Change the display timeout?",
        effect=(
            "The radio restarts to apply the change. It hears and sends nothing until it is "
            "back. BunnyUI then reads the timeout again to check it."
        ),
        apply="Change timeout and restart radio",
        choices=(),
        recovery=None,
        confirm=None,
    ),
    "preset": SettingForm(
        label="Modem preset",
        hint="The list goes from the longest range to the fastest. "
        "All radios of one mesh need the same preset.",
        saved="Saved modem preset",
        read="Read preset from radio",
        review="Change the modem preset?",
        effect=(
            "The radio switches at once. It then hears only radios with the new preset, and "
            "radios with the old one no longer hear it. BunnyUI reads the preset back to check it."
        ),
        apply="Change preset",
        choices=(),
        recovery=(
            "This connection does not use the radio path, so it keeps working. To return to the "
            "mesh, choose the earlier preset here or in the phone app."
        ),
        confirm=None,
    ),
    "restart": SettingForm(
        label="What should the radio do?",
        hint="A restart keeps all settings of the radio.",
        saved="Starts that the radio counted",
        read="Read starts from radio",
        review="Restart this radio?",
        effect=(
            "The radio hears and sends nothing until it is back, usually within a minute. Phone "
            "apps lose their connection. BunnyUI connects again and checks that the radio "
            "counted a new start."
        ),
        apply="Restart radio",
        choices=(),
        recovery=(
            "If the radio does not come back, disconnect its power and its cable, wait a few "
            "seconds, and connect them again. If BunnyUI still cannot find it, check its port in "
            "the settings of this connection."
        ),
        confirm=None,
    ),
}
_REMOTE_NAME = replace(
    _FORMS["name"],
    effect=(
        "The connected radio sends the change over the mesh, and BunnyUI reads the name back to "
        "check it. The radio then restarts, and it may announce its new name."
    ),
)
_MESHCORE_NAME = replace(
    _FORMS["name"],
    label="Name",
    hint=(
        "Use up to 31 UTF-8 bytes. A radio that shares its location announces only the first "
        "23. Some letters take more than one byte."
    ),
    saved="Saved name",
    effect=(
        "Other radios see the new name after this radio announces itself again. "
        "BunnyUI reads the name back to check the change."
    ),
)


def form(
    setting: RadioSetting,
    target: str,
    value: str | int | None = None,
    zero: int | None = None,
    native_id: str | None = None,
) -> SettingForm:
    """Return the form of one setting. An unusual saved value stays among its choices."""
    if setting in ("name", "remote"):
        if is_meshcore(target):
            return _MESHCORE_NAME
        return _REMOTE_NAME if setting == "remote" else _FORMS["name"]
    base = _FORMS[setting]
    if setting == "restart":
        starts = value if isinstance(value, int) else 0
        choices = (
            SettingChoice(starts, "Keep running"),
            SettingChoice(starts + 1, "Restart the radio"),
        )
        return replace(base, choices=choices, confirm=confirmation(setting, native_id))
    values = TIMEOUTS if setting == "display" else OFFERED
    if isinstance(value, int) and value not in values:
        values = sorted({*values, value}) if setting == "display" else (value, *values)
    return replace(
        base,
        choices=tuple(SettingChoice(item, value_text(setting, item, zero)) for item in values),
        confirm=confirmation(setting, native_id),
    )


def confirmation(setting: RadioSetting, native_id: str | None) -> str | None:
    """The end of the radio's ID, which a person types before a change that can cut off access."""
    return native_id[-4:] if native_id and setting in GUARDED else None


def access_note(setting: RadioSetting, target: str, public_key: str | None) -> str | None:
    """Say what a permission makes possible, before an owner allows it."""
    if setting in GUARDED:
        words = _FORMS[setting]
        return f"{words.effect} {words.recovery}"
    if setting != "remote" or public_key is None:
        return None
    key = f"BunnyUI accepts replies only from the public key that starts with {public_key[:8]}."
    if is_meshcore(target):
        return (
            "The connected radio signs in to this repeater without a password and asks for its "
            "name. A repeater with an open guest access can keep the connected radio in its "
            f"list of guests. BunnyUI can only read this name. {key}"
        )
    return (
        "The connected radio sends each request over the mesh. This radio must already list the "
        "connected radio's public key as an administrator, and it can mark the connected radio "
        f"as a favorite. {key}"
    )


def refusal(
    setting: RadioSetting, target: str, value: str | int | None, saved: str | int | None = None
) -> AuthError | None:
    """Refuse a value outside the limits of the tested firmware, and one that changes nothing."""
    if setting in ("name", "remote"):
        if is_meshcore(target):
            if not isinstance(value, str) or not valid_meshcore_name(value):
                return AuthError("invalid_meshcore_name", 422)
        elif not isinstance(value, str) or not valid_owner_name(value):
            return AuthError("invalid_owner_name", 422)
        return AuthError("owner_name_unchanged", 422) if value == saved else None
    if setting == "preset":
        if value not in OFFERED:
            return AuthError("invalid_modem_preset", 422)
        return AuthError("modem_preset_unchanged", 422) if value == saved else None
    if setting == "restart":
        if value == saved:
            return AuthError("owner_restart_unchanged", 422)
        # Another number belongs to an older reading.
        stale = isinstance(saved, int) and value != saved + 1
        return AuthError("owner_revision_conflict", 409) if stale else None
    if not isinstance(value, int) or not valid_display_timeout(value):
        return AuthError("invalid_display_timeout", 422)
    same = isinstance(saved, int) and same_display_timeout(value, saved)
    return AuthError("display_timeout_unchanged", 422) if same else None
