"""What the endpoint service and the session service need from storage."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from bunnyui.domain.command_routing import CommandRadio, CommandTarget, Operation
from bunnyui.domain.virtual_nodes import VirtualNode, VirtualNodeSettings, VirtualNodeStatus


class VirtualNodeRepository(Protocol):
    """Every change names an actor and a request key, and an exact retry repeats nothing."""

    def nodes(self) -> tuple[VirtualNode, ...]: ...

    def node(self, node_id: str) -> VirtualNode: ...

    def create(
        self, settings: VirtualNodeSettings, actor: str, request_key: str
    ) -> VirtualNode: ...

    def save(
        self,
        node_id: str,
        revision: int,
        settings: VirtualNodeSettings,
        actor: str,
        request_key: str,
    ) -> VirtualNode: ...

    def delete(self, node_id: str, revision: int, actor: str, request_key: str) -> None: ...

    def set_administration(
        self, node_id: str, revision: int, allowed: bool, actor: str, request_key: str
    ) -> VirtualNode: ...


@dataclass(frozen=True)
class SessionName:
    """A name on the tailnet that leads to one of the virtual nodes."""

    id: str
    virtual_node_id: str
    # A retiring name keeps its connected apps for a moment, and accepts no new one.
    accepting: bool = True


@dataclass(frozen=True)
class ReplayPacket:
    """Only the metadata needed to honor deletion in the in-memory replay."""

    source_id: str
    sender: int
    to: int
    channel_name: str | None
    packet_id: int
    at: datetime


@dataclass(frozen=True)
class SessionSource:
    """The network and radio identity configured for a served source."""

    id: str
    network_id: str
    node_id: str | None


@dataclass(frozen=True)
class SessionPlan:
    """What the session service should run at present."""

    epoch: str
    nodes: tuple[VirtualNode, ...]
    names: tuple[SessionName, ...] = ()
    deleted: frozenset[ReplayPacket] = frozenset()
    # These may be copies of a deleted message, or new messages that nothing has recorded yet.
    withheld: frozenset[ReplayPacket] = frozenset()
    sources: tuple[SessionSource, ...] | None = None


@dataclass(frozen=True)
class LiveRadio:
    """The radio session behind an endpoint, as its own source process reports it."""

    source_id: str
    generation: int
    hop_limit: int


class VirtualNodeRuntime(Protocol):
    def plan(self, cached: tuple[ReplayPacket, ...] = ()) -> SessionPlan: ...

    def report(self, statuses: dict[str, VirtualNodeStatus], at: datetime) -> None: ...

    def route(
        self, node_id: str, radio: LiveRadio, operation: Operation, target: int
    ) -> tuple[CommandRadio, CommandTarget]: ...

    def authorize_write(
        self, node_id: str, kind: str, epoch: str, source_id: str, generation: int, revision: int
    ) -> None: ...
