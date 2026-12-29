"""What a person with permission to read messages sees. A representation leaves text out."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import WAITING_STATES, CommandState
from bunnyui.domain.messages import ConversationKind, MessageOrigin, TextState

MAX_CONVERSATIONS = 500
MAX_MESSAGE_PAGE = 100
# A count stops here. A person needs no exact number above it.
MAX_UNREAD = 100


class DeliveryState(StrEnum):
    """What is known about a message that left, or did not leave, through BunnyUI."""

    WAITING = "waiting"
    # The radio took the message. Nobody confirmed that a node received it.
    SENT = "sent"
    # The target confirmed a direct message. A channel message never gets here.
    DELIVERED = "delivered"
    NO_CONFIRMATION = "no_confirmation"
    REFUSED = "refused"
    # The connection to the radio ended while the message was leaving.
    UNKNOWN = "unknown"
    EXPIRED = "expired"
    CANCELED = "canceled"


def delivery_state(state: CommandState, operation: Operation) -> DeliveryState:
    if state in WAITING_STATES:
        return DeliveryState.WAITING
    match state:
        case CommandState.COMPLETED:
            return DeliveryState.DELIVERED
        case CommandState.NO_RESPONSE if operation is Operation.DIRECT_TEXT:
            return DeliveryState.NO_CONFIRMATION
        case CommandState.REJECTED:
            return DeliveryState.REFUSED
        case CommandState.OUTCOME_UNKNOWN:
            return DeliveryState.UNKNOWN
        case CommandState.EXPIRED:
            return DeliveryState.EXPIRED
        case CommandState.CANCELED:
            return DeliveryState.CANCELED
        case _:
            # Nothing answers a channel message, so its end adds no knowledge.
            return DeliveryState.SENT


@dataclass(frozen=True)
class MessageNode:
    id: str
    native_id: str
    # Absent until a node record or a packet names the node.
    name: str | None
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


@dataclass(frozen=True)
class MessageDecoding:
    """The later decoding that made a stored packet readable."""

    job_id: str
    channel_id: str
    key_revision: int
    at: datetime


@dataclass(frozen=True)
class Message:
    id: str
    sequence: int
    sender: MessageNode
    at: datetime
    origin: MessageOrigin
    outgoing: bool
    text: str | None = field(repr=False)
    text_state: TextState
    # The packet that this message answers, and its message when that is known.
    answers_packet: bool
    reply_to: str | None
    tapback: bool
    verified: bool
    conflicting: bool
    receptions: tuple[MessageReception, ...]
    delivery: MessageDelivery | None
    decoding: MessageDecoding | None


@dataclass(frozen=True)
class MessagePage:
    """Messages from newest to oldest. Pass `next_before` back to continue."""

    conversation: Conversation
    messages: tuple[Message, ...]
    next_before: str | None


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
