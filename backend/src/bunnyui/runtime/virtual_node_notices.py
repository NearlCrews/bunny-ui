"""What a connected app shows a person when BunnyUI refuses or loses something.

Both pinned apps show these sentences as they are, and one of them as a dialog. Requests that
an app makes by itself are therefore refused without a sentence.
"""

from bunnyui_meshtastic.generated.meshtastic import mesh_pb2

LOST_RADIO = (
    "BunnyUI lost its connection to the radio. You can read, but not send, until it returns."
)
RADIO_RETURNED = "BunnyUI is connected to the radio again."
OLD_DATA = "BunnyUI has no connection to the radio now. This is the last data that it received."
UNCERTAIN = (
    "BunnyUI cannot tell whether this left the radio. Check for an answer before you send it again."
)
_ERROR = mesh_pb2.Routing
_ERRORS = {
    "radio_unavailable": _ERROR.NO_INTERFACE,
    "storage_unavailable": _ERROR.NO_INTERFACE,
    "source_ownership_lost": _ERROR.NO_INTERFACE,
    "client_request_unavailable": _ERROR.NO_INTERFACE,
    "client_queue_full": _ERROR.RATE_LIMIT_EXCEEDED,
    "command_queue_full": _ERROR.RATE_LIMIT_EXCEEDED,
    "command_expired": _ERROR.RATE_LIMIT_EXCEEDED,
    "expired": _ERROR.RATE_LIMIT_EXCEEDED,
    "radio_busy": _ERROR.RATE_LIMIT_EXCEEDED,
    "radio_channel_disabled": _ERROR.NO_CHANNEL,
    "transmissions_paused": _ERROR.NOT_AUTHORIZED,
    "canceled": _ERROR.NOT_AUTHORIZED,
    "app_sending_off": _ERROR.NOT_AUTHORIZED,
    "other_target": _ERROR.NOT_AUTHORIZED,
    "administration_not_allowed": _ERROR.NOT_AUTHORIZED,
    "virtual_node_disabled": _ERROR.NOT_AUTHORIZED,
}
_LIMITS = "Not sent: too much is already waiting for this radio. Try again in a minute."
_SETTINGS = (
    "BunnyUI did not change the radio's settings. An administrator can allow it for an hour."
)
_NOTICES = {
    "radio_unavailable": "Not sent: BunnyUI has no connection to the radio.",
    "storage_unavailable": "Not sent: BunnyUI cannot reach its database. Receiving still works.",
    "client_queue_full": _LIMITS,
    "command_queue_full": _LIMITS,
    "command_expired": _LIMITS,
    "expired": _LIMITS,
    "transmissions_paused": "Not sent: sending is paused in BunnyUI. An operator can resume it.",
    "canceled": "Not sent: an operator canceled it in BunnyUI.",
    "identity_conflict": "Not sent: two different keys claim this node.",
    "command_target_not_found": "Not sent: BunnyUI does not know this node yet.",
    "radio_channel_disabled": "Not sent: this channel is off on the radio.",
    "app_sending_off": "Not sent: BunnyUI lets this app read, but not send.",
    "other_target": "Not sent: this connection reaches only one remote node.",
    "remote_administration": "BunnyUI does not change the settings of remote nodes for an app.",
    "message_too_long": "Not sent: the message is too long for one packet.",
    "settings_not_read": "Not changed: BunnyUI is still reading the settings. Try again soon.",
    "radio_busy": "Not changed: BunnyUI is using the radio's settings. Try again in a moment.",
    "administration_not_allowed": _SETTINGS,
}
_LIMITED = "Not changed: this connection to one remote node never changes settings."
_READING = "Not changed: this phone app connection lets apps read, but not change anything."
_NEVER = "Not done: BunnyUI never does this for an app, even while settings can change."
# The iPhone app asks for this by itself when a person writes to a node for the first time.
_FAVORITES = (
    "The radio's favorites did not change, because BunnyUI never changes them for an app. "
    "Your messages are not affected."
)
_CHANGEABLE = frozenset({"set_owner", "set_config", "set_module_config", "set_channel"})
_ACTIONS = ("set_", "remove_", "reboot_", "shutdown_", "factory_reset_", "nodedb_reset")


def refusal_error(code: str) -> int:
    return _ERRORS.get(code, _ERROR.BAD_REQUEST)


def known_notice(code: str, *, limited: bool = False, reading: bool = False) -> str | None:
    """Return the sentence for one refusal, or None where an app only repeats a habit.

    An endpoint for one remote node is `limited`, and one whose apps cannot send is `reading`.
    Nobody can allow settings changes on either of them.
    """
    if code in _CHANGEABLE:
        return _LIMITED if limited else _READING if reading else _SETTINGS
    if code in {"set_favorite_node", "remove_favorite_node"}:
        return _FAVORITES
    return _NEVER if code.startswith(_ACTIONS) else _NOTICES.get(code)


def refusal_notice(code: str) -> str:
    return known_notice(code) or f"BunnyUI refused this request ({code})."


def routed_notice(gateway: str, target: str) -> str:
    return (
        f"You are connected to {gateway}. It passes your messages and requests on "
        f"to {target} by radio. Settings of {target} are not available here."
    )
