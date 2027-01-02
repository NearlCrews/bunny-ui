"""What a person with permission to read messages sees. A representation leaves text out."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import CommandState
from bunnyui.domain.messages import ConversationKind, MessageOrigin, TextState

MAX_CONVERSATIONS = 500
MAX_MESSAGE_PAGE = 100
# A count stops here. A person needs no exact number above it.
MAX_UNREAD = 100
MAX_UNREAD_TOTAL = 1000
MAX_REACTIONS_PER_MESSAGE = 100
MAX_CURSOR_LENGTH = 256
MAX_SEARCH_QUERY = 120
MAX_SEARCH_TERMS = 8
MAX_SEARCH_PAGE = 50
MAX_UNSEARCHABLE_CHANNELS = 50
MAX_MISSING_TEXT_COUNT = 1000
SEARCH_TIMEOUT_MS = 5000
REPLY_CLOCK_SKEW = timedelta(seconds=30)

ReactionMode = Literal["listed", "attached"]
MessageAnchor = Literal["latest", "unread"]


class DeliveryState(StrEnum):
    """What is known about a message that left, or did not leave, through BunnyUI."""

    WAITING = "waiting"
    # Handed to the radio or broker proxy without proof yet that the radio transmitted it.
    DISPATCHED = "dispatched"
    # The radio reported transmission, or another node received or repeated it over RF.
    SENT = "sent"
    # The target confirmed a direct message. A channel message never gets here.
    DELIVERED = "delivered"
    NO_CONFIRMATION = "no_confirmation"
    REFUSED = "refused"
    # The connection to the radio ended while the message was leaving.
    UNKNOWN = "unknown"
    EXPIRED = "expired"
    CANCELED = "canceled"


def delivery_state(
    state: CommandState, operation: Operation, *, transmitted: bool = False
) -> DeliveryState:
    match state:
        case CommandState.ACCEPTED | CommandState.QUEUED:
            return DeliveryState.WAITING
        case CommandState.COMPLETED:
            return DeliveryState.DELIVERED
        case CommandState.NO_RESPONSE if operation is Operation.DIRECT_TEXT:
            return DeliveryState.NO_CONFIRMATION
        case CommandState.NO_RESPONSE:
            return DeliveryState.SENT if transmitted else DeliveryState.DISPATCHED
        case CommandState.REJECTED:
            return DeliveryState.REFUSED
        case CommandState.OUTCOME_UNKNOWN:
            return DeliveryState.UNKNOWN
        case CommandState.EXPIRED:
            return DeliveryState.EXPIRED
        case CommandState.CANCELED:
            return DeliveryState.CANCELED
        case CommandState.TRANSMITTED | CommandState.GATEWAY_HANDLED:
            return DeliveryState.SENT
        case CommandState.DISPATCHED | CommandState.BROKER_ACCEPTED:
            return DeliveryState.SENT if transmitted else DeliveryState.DISPATCHED


DeliveryEvidenceKind = Literal[
    "broker_ack",
    "broker_copy",
    "transmit_report",
    "routing_ack",
    "routing_error",
]


@dataclass(frozen=True)
class DeliveryEvidence:
    """One sanitized command observation shown in delivery history."""

    kind: DeliveryEvidenceKind
    at: datetime
    source_id: str
    source_name: str | None
    gateway_id: str | None
    gateway_name: str | None
    via_mqtt: bool
    self_origin: bool
    error_code: str | None


@dataclass(frozen=True)
class CancelAuthority:
    """Who is reading messages, to decide which waiting commands they may cancel."""

    can_cancel_any: bool
    actor: str
    can_cancel_own: bool


@dataclass(frozen=True)
class MessageNode:
    id: str
    native_id: str
    # Absent until a node record or a packet names the node.
    name: str | None
    # The newest of its own short names, which a radio can show in up to four letters or a sign.
    short_name: str | None
    # A radio that BunnyUI is configured to use.
    own: bool


@dataclass(frozen=True)
class MessagePreview:
    """The newest message of a conversation that is not a reaction, for the list."""

    sender: MessageNode
    outgoing: bool
    origin: MessageOrigin
    text: str | None = field(repr=False)
    text_state: TextState


@dataclass(frozen=True)
class MessagePolicy:
    network_id: str
    network_name: str
    store_direct: bool
    revision: int


@dataclass(frozen=True)
class MessageRetention:
    days: int
    revision: int
    can_edit: bool = False


@dataclass(frozen=True)
class RepliesToYou:
    """Received messages that answer an own message or mention an own radio, and wait for review."""

    # Up to `MAX_UNREAD`.
    count: int
    # The oldest of them.
    next_id: str | None
    next_sequence: int | None
    # Everything up to here was reviewed. Of two answers, the one with the higher number is newer.
    reviewed_sequence: int


@dataclass(frozen=True)
class Conversation:
    id: str
    network_id: str
    kind: ConversationKind
    channel: str | None
    # The one channel of its network with the name that new radios give theirs. It can still have
    # a key of its own, which BunnyUI does not know, so fewer people may read it.
    everyone: bool
    nodes: tuple[MessageNode, ...]
    # What applies to the next message. Earlier messages keep the state they have.
    stores_text: bool
    revision: int
    latest_at: datetime | None
    latest: MessagePreview | None
    # Messages with text that arrived after the read position, up to `MAX_UNREAD`.
    unread: int
    read_sequence: int
    # Highest sequence of a non-tapback message in this conversation, or 0 when empty.
    latest_sequence: int
    peer_wrote_last: bool
    replies_to_you: RepliesToYou


@dataclass(frozen=True)
class MessageRadio:
    """A radio from which a person can open a direct conversation."""

    source_id: str
    network_id: str
    name: str


@dataclass(frozen=True)
class ConversationList:
    policies: tuple[MessagePolicy, ...]
    radios: tuple[MessageRadio, ...]
    conversations: tuple[Conversation, ...]
    truncated: bool
    unread_total: int
    max_sequence: int
    next_before: str | None


@dataclass(frozen=True)
class MessageReception:
    source_id: str
    source_name: str | None
    received_at: datetime
    via_mqtt: bool
    snr_db: float | None
    rssi_dbm: float | None
    hops_away: int | None
    ingest_class: str


@dataclass(frozen=True)
class MessageDelivery:
    command_id: str
    state: DeliveryState
    reason: str | None
    changed_at: datetime
    source_id: str
    queued_at: datetime
    earliest_send_at: datetime | None
    dispatched_at: datetime | None
    response_deadline: datetime | None
    can_cancel: bool
    evidence: tuple[DeliveryEvidence, ...]


@dataclass(frozen=True)
class MessageDecoding:
    """The later decoding that made a stored packet readable."""

    job_id: str
    channel_id: str
    key_revision: int
    at: datetime


@dataclass(frozen=True)
class ReplyPreview:
    """Summary of the parent message that a reply answers, without leaking deleted text."""

    id: str
    sender: MessageNode
    outgoing: bool
    at: datetime
    text: str | None = field(repr=False)
    text_state: TextState


@dataclass(frozen=True)
class MessageReaction:
    """One reaction attached to its parent message."""

    id: str
    sequence: int
    packet_id: int | None
    sender: MessageNode
    at: datetime
    origin: MessageOrigin
    outgoing: bool
    text: str | None = field(repr=False)
    text_state: TextState
    verified: bool
    conflicting: bool
    receptions: tuple[MessageReception, ...]
    delivery: MessageDelivery | None
    decoding: MessageDecoding | None


@dataclass(frozen=True)
class Message:
    id: str
    sequence: int
    packet_id: int | None
    sender: MessageNode
    at: datetime
    origin: MessageOrigin
    outgoing: bool
    text: str | None = field(repr=False)
    text_state: TextState
    # The packet that this message answers, and its message when that is known.
    answers_packet: bool
    reply_to: str | None
    reply_preview: ReplyPreview | None
    # It answers an own message or mentions an own radio, as in `RepliesToYou`.
    to_you: bool
    tapback: bool
    verified: bool
    conflicting: bool
    receptions: tuple[MessageReception, ...]
    delivery: MessageDelivery | None
    decoding: MessageDecoding | None
    reactions: tuple[MessageReaction, ...]


@dataclass(frozen=True)
class MessagePage:
    """Messages from newest to oldest. Pass `next_before` or `next_after` back to continue."""

    conversation: Conversation
    messages: tuple[Message, ...]
    next_before: str | None
    next_after: str | None
    anchor_id: str | None
    first_unread_id: str | None


@dataclass(frozen=True)
class MessageSender:
    """A radio that belongs to a conversation, and why it cannot send at present."""

    source_id: str
    name: str
    physical_id: str
    ready: bool
    reason: str | None
    # Where the radio has the channel. Radios can have it at different places.
    channel_index: int | None
    # The radio also passes a message on this channel to its MQTT server.
    over_mqtt: bool


@dataclass(frozen=True)
class MessageSenders:
    epoch: str
    paused: bool
    max_bytes: int
    senders: tuple[MessageSender, ...]


@dataclass(frozen=True)
class ReadPosition:
    conversation_id: str
    sequence: int
    replies_to_you: RepliesToYou


@dataclass(frozen=True)
class MarkAllReadResult:
    updated: int
    read_sequence: int


@dataclass(frozen=True)
class MessageSearchQuery:
    """Validated search parameters. Terms are excluded from repr so words never enter logs."""

    terms: tuple[str, ...] = field(repr=False)
    conversation_id: str | None = None
    sender_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    before: str | None = None
    limit: int = 25


@dataclass(frozen=True)
class UnsearchableChannel:
    id: str
    network_id: str
    channel: str
    everyone: bool


@dataclass(frozen=True)
class MessageSearchHit:
    conversation_id: str
    conversation_kind: ConversationKind
    conversation_channel: str | None
    conversation_everyone: bool
    conversation_nodes: tuple[MessageNode, ...]
    message: Message


@dataclass(frozen=True)
class MessageSearchPage:
    hits: tuple[MessageSearchHit, ...]
    next_before: str | None
    retention_days: int
    unsearchable_channels: tuple[UnsearchableChannel, ...]
    unsearchable_channels_truncated: bool
    missing_text_count: int
