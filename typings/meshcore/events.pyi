from enum import Enum
from typing import Any

class EventType(Enum):
    CONTACTS = "contacts"
    SELF_INFO = "self_info"
    CONTACT_MSG_RECV = "contact_message"
    CHANNEL_MSG_RECV = "channel_message"
    CHANNEL_DATA_RECV = "channel_data"
    CURRENT_TIME = "time_update"
    NO_MORE_MSGS = "no_more_messages"
    CONTACT_URI = "contact_uri"
    BATTERY = "battery_info"
    DEVICE_INFO = "device_info"
    MSG_SENT = "message_sent"
    NEW_CONTACT = "new_contact"
    NEXT_CONTACT = "next_contact"
    AUTOADD_CONFIG = "autoadd_config"
    ADVERT_PATH = "advert_path"
    CLI_REPLY = "cli_reply"

    # Push notifications
    ADVERTISEMENT = "advertisement"
    PATH_UPDATE = "path_update"
    ACK = "acknowledgement"
    MESSAGES_WAITING = "messages_waiting"
    RAW_DATA = "raw_data"
    LOGIN_SUCCESS = "login_success"
    LOGIN_FAILED = "login_failed"
    STATUS_RESPONSE = "status_response"
    LOG_DATA = "log_data"
    TRACE_DATA = "trace_data"
    RX_LOG_DATA = "rx_log_data"
    TELEMETRY_RESPONSE = "telemetry_response"
    PUSHED_TELEMETRY = "pushed_telemetry"
    BINARY_RESPONSE = "binary_response"
    MMA_RESPONSE = "mma_response"
    ACL_RESPONSE = "acl_response"
    CUSTOM_VARS = "custom_vars"
    STATS_CORE = "stats_core"
    STATS_RADIO = "stats_radio"
    STATS_PACKETS = "stats_packets"
    CHANNEL_INFO = "channel_info"
    PATH_RESPONSE = "path_response"
    PRIVATE_KEY = "private_key"
    DISABLED = "disabled"
    CONTACT_DELETED = "contact_deleted"
    CONTACTS_FULL = "contacts_full"
    TUNING_PARAMS = "tuning_params"
    CONTROL_DATA = "control_data"
    DISCOVER_RESPONSE = "discover_response"
    NEIGHBOURS_RESPONSE = "neighbours_response"
    SIGN_START = "sign_start"
    SIGNATURE = "signature"
    ALLOWED_REPEAT_FREQ = "allowed_repeat_freq"
    DEFAULT_FLOOD_SCOPE = "default_flood_scope"

    # Command response types
    OK = "command_ok"
    ERROR = "command_error"

    # Connection events
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"

class Event:
    type: EventType
    payload: Any
    attributes: dict[str, Any]
    def __init__(
        self, type: EventType, payload: Any, attributes: dict[str, Any] | None = ..., **kwargs: Any
    ) -> None: ...

class EventDispatcher:
    def __init__(self) -> None: ...
    async def dispatch(self, event: Event) -> None: ...
