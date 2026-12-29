"""Bounded public views of the command queue and its transmission control."""

from dataclasses import dataclass, field

from bunnyui.domain.command_routing import CommandRadio, CommandTarget
from bunnyui.domain.commands import Command

MAX_COMMAND_PAGE = 100


@dataclass(frozen=True)
class CommandControl:
    """Whether transmissions are paused, and the revision that a change must name."""

    paused: bool
    revision: int
    epoch: str


@dataclass(frozen=True)
class CommandPage:
    """Commands from newest to oldest. Pass `next_after` back to continue."""

    commands: tuple[Command, ...]
    next_after: str | None


@dataclass(frozen=True)
class CommandSourceOption:
    id: str
    name: str
    physical_id: str
    ready: bool
    reason: str | None
    hop_limit: int | None
    channel_indices: tuple[int, ...]
    # The name of each channel by its index, for those who may send. A channel can have none.
    channel_names: dict[str, str] = field(default_factory=lambda: dict[str, str]())


@dataclass(frozen=True)
class NodeCommandCapabilities:
    node_id: str
    native_id: str
    network_id: str
    protocol: str
    mqtt_only: bool
    identity_review_needed: bool
    reason: str | None
    sources: tuple[CommandSourceOption, ...]
    sources_truncated: bool
    epoch: str


@dataclass(frozen=True)
class PreparedCommandRoute:
    radio: CommandRadio
    target: CommandTarget
    epoch: str
