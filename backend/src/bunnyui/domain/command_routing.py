"""Who sends a command, to whom, and why an operation is unavailable.

A command always leaves through one connected physical radio, under that radio's own
identity. Nothing here selects a radio, transmits, or holds key material. Permission
checks belong to the calling service.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType

from bunnyui.domain.meshcore_sources import meshcore_public_key
from bunnyui.domain.observations import Protocol, require_utc
from bunnyui.domain.sources import SourceError, identifier, node_number

MAX_HOP_LIMIT = 7
MAX_CHANNEL_INDEX = 7
MAX_GENERATION = 2**63 - 1
MAX_OBSERVER_SOURCES = 16
MAX_QUEUE_TIME = timedelta(hours=24)
MIN_RESPONSE_SECONDS = 5
MAX_RESPONSE_SECONDS = 600
_MESHCORE_PREFIX = "meshcore:"
# The address of a channel message. It names no node, so nothing can answer as its target.
BROADCAST_ID = "!ffffffff"
# Text must fit one packet beside its reply reference, its header, and its encryption.
MAX_TEXT_BYTES = 200
# The payload limit of the firmware. An app chooses its own text, up to this size.
MAX_CLIENT_TEXT_BYTES = 233
MAX_TAPBACK_BYTES = 16


class CommandError(ValueError):
    """A command value or transition is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


def require_time(value: datetime) -> None:
    try:
        require_utc(value)
    except ValueError as error:
        raise CommandError("timestamp_not_utc") from error


def require_identifier(value: str) -> None:
    try:
        identifier(value)
    except SourceError as error:
        raise CommandError(error.code) from error


def require_range(value: int, low: int, high: int, code: str) -> None:
    # An exact type check excludes booleans, which Python accepts as 0 and 1.
    if type(value) is not int or not low <= value <= high:
        raise CommandError(code)


def require_public_key(value: str | None) -> None:
    if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
        raise CommandError("invalid_public_key")


def native_identity(protocol: Protocol, value: str) -> str:
    """Return the canonical native identity, in the form that ownership locks use."""
    try:
        if protocol is Protocol.MESHTASTIC:
            node_number(value)
            return value.lower()
        if not value.startswith(_MESHCORE_PREFIX):
            raise CommandError("invalid_native_node")
        return _MESHCORE_PREFIX + meshcore_public_key(value.removeprefix(_MESHCORE_PREFIX))
    except SourceError as error:
        raise CommandError(error.code) from error


class Operation(StrEnum):
    """What a radio can be asked to send. Everything else is refused.

    An operator can request `DIAGNOSTICS`. Only a rule sends a tapback or a reply, as an
    answer to a message that the same radio received. A person sends `PERSONAL_TEXTS`, in
    the browser or in an app that is connected to a virtual node.
    """

    TRACEROUTE = "traceroute"
    REQUEST_NODE_INFO = "request_node_info"
    REQUEST_POSITION = "request_position"
    REQUEST_TELEMETRY = "request_telemetry"
    REQUEST_NEIGHBOR_INFO = "request_neighbor_info"
    CHANNEL_TAPBACK = "channel_tapback"
    CHANNEL_REPLY = "channel_reply"
    CHANNEL_TEXT = "channel_text"
    DIRECT_TEXT = "direct_text"


CHANNEL_MESSAGES = frozenset(
    {Operation.CHANNEL_TAPBACK, Operation.CHANNEL_REPLY, Operation.CHANNEL_TEXT}
)
PERSONAL_TEXTS = frozenset({Operation.CHANNEL_TEXT, Operation.DIRECT_TEXT})
MESSAGES = CHANNEL_MESSAGES | PERSONAL_TEXTS
DIAGNOSTICS = tuple(item for item in Operation if item not in MESSAGES)


class CapabilityReason(StrEnum):
    NO_COMMAND_RADIO_SELECTED = "no_command_radio_selected"
    NO_CONNECTED_RADIO = "no_connected_radio"
    DIFFERENT_NETWORK = "different_network"
    TARGET_IS_RADIO = "target_is_radio"
    CONFIGURED_HOP_LIMIT_UNKNOWN = "configured_hop_limit_unknown"
    # The only reason that accompanies a supported operation. The settings of the remote
    # gateway stay unknown until a reply arrives.
    REMOTE_GATEWAY_UNPROVEN = "remote_gateway_unproven"
    MESHCORE_LOGIN_UNPROVEN = "meshcore_login_unproven"
    MESHCORE_OPERATION_UNPROVEN = "meshcore_operation_unproven"
    REMOTE_ADMINISTRATION_UNPROVEN = "remote_administration_unproven"
    MESSAGING_NOT_AVAILABLE = "messaging_not_available"


# Later features, listed so that a capability view can explain them. They are not
# operations, and no request can name one.
UNSUPPORTED_FEATURES: Mapping[Protocol, Mapping[str, CapabilityReason]] = MappingProxyType(
    {
        Protocol.MESHTASTIC: MappingProxyType(
            {
                "messages": CapabilityReason.MESSAGING_NOT_AVAILABLE,
                "remote_administration": CapabilityReason.REMOTE_ADMINISTRATION_UNPROVEN,
            }
        ),
        Protocol.MESHCORE: MappingProxyType(
            {
                "messages": CapabilityReason.MESSAGING_NOT_AVAILABLE,
                "login": CapabilityReason.MESHCORE_LOGIN_UNPROVEN,
                "remote_administration": CapabilityReason.MESHCORE_LOGIN_UNPROVEN,
            }
        ),
    }
)
# A login transmits and changes the repeater's access list, so it is never implied.
_MESHCORE_NEEDS_LOGIN = frozenset({Operation.REQUEST_TELEMETRY, Operation.REQUEST_NEIGHBOR_INFO})


@dataclass(frozen=True)
class CommandRadio:
    """One connected physical radio, as its owning source process currently holds it.

    `physical_id` is both the key of the shared queue and the sender on the air. There is
    no separate sender field, so a command cannot claim another identity.
    """

    source_id: str
    network_id: str
    protocol: Protocol
    physical_id: str
    generation: int
    configured_hop_limit: int | None = None
    # The operator chose this radio for targets that only MQTT reaches.
    selected_for_mqtt: bool = False

    def __post_init__(self) -> None:
        require_identifier(self.source_id)
        require_identifier(self.network_id)
        object.__setattr__(self, "physical_id", native_identity(self.protocol, self.physical_id))
        # Generation 0 belongs to a source that has never started.
        require_range(self.generation, 1, MAX_GENERATION, "invalid_source_generation")
        if self.configured_hop_limit is not None:
            require_range(self.configured_hop_limit, 0, MAX_HOP_LIMIT, "invalid_hop_limit")


@dataclass(frozen=True)
class CommandTarget:
    network_id: str
    protocol: Protocol
    native_id: str
    # Only an MQTT subscription hears this node, so the path needs a remote gateway.
    mqtt_only: bool
    # Every node on the channel, instead of one node.
    broadcast: bool = False

    def __post_init__(self) -> None:
        require_identifier(self.network_id)
        if self.broadcast:
            if self.native_id != BROADCAST_ID or self.mqtt_only:
                raise CommandError("invalid_native_node")
            return
        object.__setattr__(self, "native_id", native_identity(self.protocol, self.native_id))


@dataclass(frozen=True)
class ChannelMessage:
    """The body of a message and the received packet that it answers, if any.

    The text is absent from every stored and displayed command. The queue keeps the text of a
    rule or of the browser apart, and supplies it once, to the source process that writes the
    packet. The text of an app waits in the memory of the processes that carry it.
    """

    reply_to: int | None
    text: str | None = field(default=None, repr=False)
    # A reaction to the answered packet instead of a message of its own.
    tapback: bool = False
    # The key that only the target of a direct message can read with. The radio compares it
    # with its own record, and refuses a mismatch.
    target_key: str | None = None
    # The named channel of a web conversation, independent of the selected radio slot.
    channel_name: str | None = None

    def __post_init__(self) -> None:
        require_public_key(self.target_key)
        if self.reply_to is not None:
            require_range(self.reply_to, 1, 0xFFFFFFFF, "invalid_packet_id")
        elif self.tapback:
            raise CommandError("invalid_packet_id")
        if self.text is not None and (
            "\0" in self.text or not 0 < len(self.text.encode()) <= MAX_CLIENT_TEXT_BYTES
        ):
            raise CommandError("invalid_message_text")


class TelemetryKind(StrEnum):
    """The measurements that a telemetry request can name."""

    DEVICE = "device_metrics"
    ENVIRONMENT = "environment_metrics"
    AIR_QUALITY = "air_quality_metrics"
    POWER = "power_metrics"
    LOCAL_STATS = "local_stats"
    HOST = "host_metrics"
    HEALTH = "health_metrics"


@dataclass(frozen=True)
class ClientPacket:
    """The choices of a connected app that its packet must keep.

    An app matches every answer by the packet ID that it chose. Dropping its request for
    public-key encryption could send a private message with a shared channel key.
    """

    endpoint_id: str
    packet_id: int
    want_ack: bool = False
    pki_encrypted: bool = False
    # The key that the app holds for the target. The radio compares it with its own.
    target_key: str | None = None

    def __post_init__(self) -> None:
        require_identifier(self.endpoint_id)
        require_range(self.packet_id, 1, 0xFFFFFFFF, "invalid_packet_id")
        require_public_key(self.target_key)


@dataclass(frozen=True)
class Capability:
    supported: bool
    reason: CapabilityReason | None = None


def command_capability(
    operation: Operation, target: CommandTarget, radio: CommandRadio | None
) -> Capability:
    """Report whether this radio can send the operation to this target, and why not."""
    reason = _unsupported_reason(operation, target, radio)
    if reason is not None:
        return Capability(False, reason)
    return Capability(True, CapabilityReason.REMOTE_GATEWAY_UNPROVEN if target.mqtt_only else None)


def _unsupported_reason(
    operation: Operation, target: CommandTarget, radio: CommandRadio | None
) -> CapabilityReason | None:
    if target.protocol is not Protocol.MESHTASTIC:
        if operation in MESSAGES:
            return CapabilityReason.MESSAGING_NOT_AVAILABLE
        if operation in _MESHCORE_NEEDS_LOGIN:
            return CapabilityReason.MESHCORE_LOGIN_UNPROVEN
        return CapabilityReason.MESHCORE_OPERATION_UNPROVEN
    if target.mqtt_only and (radio is None or not radio.selected_for_mqtt):
        return CapabilityReason.NO_COMMAND_RADIO_SELECTED
    if radio is None:
        return CapabilityReason.NO_CONNECTED_RADIO
    if (radio.network_id, radio.protocol) != (target.network_id, target.protocol):
        return CapabilityReason.DIFFERENT_NETWORK
    if radio.physical_id == target.native_id:
        return CapabilityReason.TARGET_IS_RADIO
    if radio.configured_hop_limit is None:
        return CapabilityReason.CONFIGURED_HOP_LIMIT_UNKNOWN
    return None


@dataclass(frozen=True)
class CommandRequest:
    """One immutable intent of a caller. It never changes a setting on the radio."""

    id: str
    operation: Operation
    radio: CommandRadio
    target: CommandTarget
    created_at: datetime
    expires_at: datetime
    response_timeout_seconds: int = 60
    channel_index: int = 0
    # None uses the hop limit that the radio is configured with at dispatch.
    hop_limit: int | None = None
    # MQTT sources whose copies of the outgoing packet count as broker evidence.
    observer_source_ids: tuple[str, ...] = ()
    # Messages only.
    message: ChannelMessage | None = None
    # Only for a request that an app sent through a virtual node.
    client: ClientPacket | None = None
    telemetry: TelemetryKind = TelemetryKind.DEVICE

    def __post_init__(self) -> None:
        require_identifier(self.id)
        try:
            object.__setattr__(self, "operation", Operation(self.operation))
        except ValueError as error:
            raise CommandError("unsupported_operation") from error
        if self.target.broadcast is not (self.operation in CHANNEL_MESSAGES) or (
            self.message is not None
        ) is not (self.operation in MESSAGES):
            raise CommandError("invalid_message_target")
        if self.message is not None and self.client is None:
            text = self.message.text
            if self.operation not in PERSONAL_TEXTS and (
                self.message.reply_to is None or self.message.tapback
            ):
                raise CommandError("invalid_packet_id")
            if text is not None and len(text.encode()) > MAX_TEXT_BYTES:
                raise CommandError("invalid_message_text")
            if self.operation is Operation.DIRECT_TEXT and self.message.target_key is None:
                # Without this key, everyone on the channel could read the message.
                raise CommandError("direct_key_unknown")
        require_time(self.created_at)
        require_time(self.expires_at)
        if not timedelta(0) < self.expires_at - self.created_at <= MAX_QUEUE_TIME:
            raise CommandError("invalid_command_expiry")
        require_range(
            self.response_timeout_seconds,
            MIN_RESPONSE_SECONDS,
            MAX_RESPONSE_SECONDS,
            "invalid_response_timeout",
        )
        require_range(self.channel_index, 0, MAX_CHANNEL_INDEX, "invalid_channel_index")
        if self.hop_limit is not None:
            require_range(self.hop_limit, 0, MAX_HOP_LIMIT, "invalid_hop_limit")
        if len(self.observer_source_ids) > MAX_OBSERVER_SOURCES:
            raise CommandError("too_many_observer_sources")
        for source_id in self.observer_source_ids:
            require_identifier(source_id)
        self.hop_limit_through(self.radio)

    def with_text(self, text: str | None) -> CommandRequest:
        """Add the separately stored text, or remove it from a value that others can see."""
        if self.message is None:
            return self
        return replace(self, message=replace(self.message, text=text))

    @property
    def response_timeout(self) -> timedelta:
        return timedelta(seconds=self.response_timeout_seconds)

    def hop_limit_through(self, radio: CommandRadio) -> int:
        """Return the packet's hop limit, or refuse a radio that cannot send the request.

        Dispatch repeats this check, because the radio's settings and its selection can
        change while a command waits.
        """
        capability = command_capability(self.operation, self.target, radio)
        configured = radio.configured_hop_limit
        if not capability.supported or configured is None:
            raise CommandError(capability.reason or "unsupported_operation")
        if self.hop_limit is None:
            return configured
        if self.hop_limit > configured:
            raise CommandError("hop_limit_above_configured")
        return self.hop_limit
