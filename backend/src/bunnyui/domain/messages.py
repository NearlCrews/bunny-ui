"""Conversations and messages: what is stored, for how long, and what is known about each.

Nothing here holds a key or reads a radio. Message text is never part of a representation,
so that a log or an error cannot show it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

TEXT_PORT = 1
# Text disappears first. The metadata of a message follows the other history.
DEFAULT_TEXT_RETENTION_DAYS = 30
TEXT_LIFETIME = timedelta(days=DEFAULT_TEXT_RETENTION_DAYS)
MESSAGE_LIFETIME = timedelta(days=90)
# The text of a message that waits for its reception to be projected.
INPUT_LIFETIME = timedelta(hours=24)
MAX_RECEPTIONS = 16


class MessageError(ValueError):
    """A message request is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


class ConversationKind(StrEnum):
    CHANNEL = "channel"
    DIRECT = "direct"


class TextState(StrEnum):
    """Why a message has text, or has none."""

    STORED = "stored"
    # The conversation did not store text when the message arrived.
    NOT_STORED = "not_stored"
    # The message arrived, but its text did not survive an outage.
    UNAVAILABLE = "unavailable"
    DELETED = "deleted"
    EXPIRED = "expired"


# A later copy can still supply the text of these. Deleted and expired text never returns.
FILLABLE_TEXT = frozenset({TextState.NOT_STORED, TextState.UNAVAILABLE})


class MessageOrigin(StrEnum):
    """What first told BunnyUI about a message."""

    RADIO = "radio"
    WEB = "web"
    APP = "app"
    RULE = "rule"
    DECODING = "decoding"


@dataclass(frozen=True)
class ConversationKey:
    """Name one conversation of a network.

    A channel is known by its name. A direct conversation is known by its two nodes, in one
    fixed order, so that both directions are the same conversation.
    """

    network_id: str
    kind: ConversationKind
    channel: str | None = None
    nodes: tuple[str, str] | None = None

    @classmethod
    def for_channel(cls, network_id: str, name: str) -> ConversationKey:
        return cls(network_id, ConversationKind.CHANNEL, channel=name)

    @classmethod
    def for_nodes(cls, network_id: str, first: str, second: str) -> ConversationKey:
        low, high = sorted((first.lower(), second.lower()))
        return cls(network_id, ConversationKind.DIRECT, nodes=(low, high))

    @property
    def parts(self) -> tuple[str, ...]:
        return (self.network_id, self.kind.value, *(self.nodes or (self.channel or "",)))


def text_policy(
    written_at: datetime | None,
    expires_through: datetime,
    *,
    enabled: bool,
    purged_before: datetime | None,
) -> TextState:
    """Decide how the text of a message should be stored if available.

    A message from before a deletion, or one that is already too old, never stores text.
    That holds however late its copy arrives. A message of unknown age stores none either.
    """
    if written_at is None:
        return TextState.NOT_STORED
    if purged_before is not None and written_at <= purged_before:
        return TextState.DELETED
    if written_at <= expires_through:
        return TextState.EXPIRED
    return TextState.STORED if enabled else TextState.NOT_STORED
