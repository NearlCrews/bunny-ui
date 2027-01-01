"""Immutable foundation observation contracts without infrastructure dependencies."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from bunnyui.domain.workspace import ReplayBatch


class Protocol(StrEnum):
    MESHTASTIC = "meshtastic"
    MESHCORE = "meshcore"


class NodeNotFound(LookupError):
    """A requested node does not exist in the current projection."""


class IdempotencyConflict(ValueError):
    """An idempotency key was reused for a different mutation."""


class InvalidCursor(ValueError):
    """An event cursor is malformed."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError("timestamps must be aware UTC")


@dataclass(frozen=True)
class Cursor:
    epoch: UUID
    sequence: int

    def __post_init__(self) -> None:
        if self.sequence < 0:
            raise InvalidCursor("event sequence must be nonnegative")

    def __str__(self) -> str:
        return f"{self.epoch}:{self.sequence}"

    @classmethod
    def parse(cls, value: str) -> Cursor:
        if len(value) > 64:
            raise InvalidCursor("invalid event cursor")
        try:
            epoch, sequence = value.split(":")
            if not sequence.isascii() or not sequence.isdecimal():
                raise ValueError
            return cls(UUID(epoch), int(sequence))
        except (ValueError, AttributeError) as exc:
            raise InvalidCursor("invalid event cursor") from exc


@dataclass(frozen=True)
class Node:
    id: str
    name: str
    protocol: Protocol
    network_id: str
    source_id: str
    watched: bool = False


@dataclass(frozen=True)
class ListedNode(Node):
    """A node of the catalog, with the ID that people know, such as !0a1b2c3d."""

    native_id: str | None = None


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    protocol: Protocol
    state: str
    capabilities: tuple[str, ...]
    # Only a configured source belongs to a network. A fixture source names none.
    network_id: str | None = None


@dataclass(frozen=True)
class Link:
    id: str
    transmitter: str
    receiver: str
    reporter: str
    source_id: str
    evidence: str
    snr_db: float | None
    observed_at: datetime

    def __post_init__(self) -> None:
        require_utc(self.observed_at)


@dataclass(frozen=True)
class FixtureBatch:
    nodes: tuple[Node, ...]
    sources: tuple[Source, ...]
    links: tuple[Link, ...]
    replay: ReplayBatch | None = None


@dataclass(frozen=True)
class SnapshotBounds:
    """Exact totals of the whole catalog, and the lists that hold only part of it."""

    node_limit: int
    source_limit: int
    link_limit: int
    total_nodes: int
    total_sources: int
    total_links: int
    nodes_truncated: bool
    sources_truncated: bool
    # Also set when a link is left out because one of its nodes is not listed.
    links_truncated: bool


@dataclass(frozen=True)
class Snapshot:
    cursor: str
    occurred_at: datetime
    fixture: bool
    nodes: tuple[ListedNode, ...]
    sources: tuple[Source, ...]
    links: tuple[Link, ...]
    transmissions_paused: bool = True
    pending_work: int = 0
    oldest_pending_at: datetime | None = None
    projection_lag_seconds: float | None = None
    # Committed work that was set aside because no retry can project it.
    quarantined_work: int = 0
    # Consecutive days after today with prepared storage. None means not reported.
    partition_days_ahead: int | None = None
    # None means not reported. It does not mean that every list is complete.
    bounds: SnapshotBounds | None = None
    rule_sent_at: datetime | None = None
    messages_cursor: str | None = None

    def __post_init__(self) -> None:
        require_utc(self.occurred_at)


@dataclass(frozen=True)
class WorkReceipt:
    work_id: str
    duplicate: bool = False
    status: str = "queued"


@dataclass(frozen=True)
class Event:
    cursor: str
    kind: str
    permission_scope: str
    occurred_at: datetime
    payload: dict[str, str | bool | int]


@dataclass(frozen=True)
class EventBatch:
    cursor: str
    events: tuple[Event, ...]
    resync: bool = False
    reason: str | None = None
