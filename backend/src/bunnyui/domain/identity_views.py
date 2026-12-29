"""Bounded public identity review and explicit link-group responses."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class IdentityKeyView:
    node_id: str
    revision: int
    public_key: str | None
    trust: str
    conflict: bool
    conflicting_key: str | None
    unverified_claim: bool
    updated_at: datetime | None


@dataclass(frozen=True)
class IdentityLinkView:
    id: str
    revision: int
    network_id: str
    protocol: str
    members: tuple[str, ...]
    active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class IdentityLinkPage:
    groups: tuple[IdentityLinkView, ...]
    next_after: str | None


@dataclass(frozen=True)
class LinkedIdentityScope:
    """An explicit query expansion, with every stored identity left intact."""

    selected_node_id: str
    group_id: str
    revision: int
    members: tuple[str, ...]


@dataclass(frozen=True)
class IdentityLinkCandidate:
    node_id: str
    name: str
    native_id: str | None
    watched: bool


@dataclass(frozen=True)
class IdentityCandidatePage:
    candidates: tuple[IdentityLinkCandidate, ...]
    next_after: str | None


@dataclass(frozen=True)
class IdentityHistoryEntry:
    id: str
    node_id: str
    occurred_at: datetime
    action: str
    public_key: str | None
    trust: str
    conflict: bool


@dataclass(frozen=True)
class IdentityHistoryPage:
    entries: tuple[IdentityHistoryEntry, ...]
    next_after: str | None
