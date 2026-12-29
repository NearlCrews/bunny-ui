"""Notable packets of the last minutes, and only the paths that a record supports.

A movement never holds message text or a position. A hop that did not name itself stays
unnamed, and a reception that was not direct says how many hops are unknown, if it can.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from bunnyui.domain.command_routing import Operation

# A browser asks again while it shows movements, so an older one is already on its list.
MOVEMENT_AGE = timedelta(minutes=15)
MAX_MOVEMENTS = 50
# The period of the default alert about a quiet node.
QUIET_PERIOD = timedelta(hours=6)

MovementKind = Literal["message", "route_request", "route", "appeared", "request", "answer"]
RouteDirection = Literal["forward", "reverse"]

REQUEST_KINDS: dict[str, MovementKind] = {
    Operation.TRACEROUTE: "route_request",
    Operation.REQUEST_NODE_INFO: "request",
    Operation.REQUEST_POSITION: "request",
    Operation.REQUEST_TELEMETRY: "request",
    Operation.REQUEST_NEIGHBOR_INFO: "request",
}


@dataclass(frozen=True)
class Hearing:
    """One radio that received the packet over the air, and what is known about the way."""

    receiver: str
    direct: bool
    # Set only for a reception that was not direct, and only when the packet tells it.
    unknown_hops: int | None
    evidence: str


@dataclass(frozen=True)
class RoutePath:
    """One direction of an answered traceroute, in the order of travel.

    An unset node did not name itself. Two neighbors in the list that are both set are one
    hop with a record. An incomplete path ends before its destination.
    """

    direction: RouteDirection
    nodes: tuple[str | None, ...]
    complete: bool
    evidence: str = "traceroute"
    # Native labels aligned with nodes, even if the radio has no projection.
    native_ids: tuple[str | None, ...] = ()
    # The signal of each hop, as the radio at its end received it. Empty without a report,
    # and unset for a hop whose signal is not known.
    snr_db: tuple[float | None, ...] = ()
    # Which hops went over MQTT, so that no radio received them. Empty if none is known to.
    mqtt: tuple[bool, ...] = ()
    observed_at: datetime | None = None
    source_id: str | None = None


@dataclass(frozen=True)
class Movement:
    # A packet of a command keeps the ID of the command, whether or not a radio heard it.
    id: str
    kind: MovementKind
    at: datetime
    network_id: str
    sender: str | None
    destination: str | None
    to_everyone: bool
    hearings: tuple[Hearing, ...] = ()
    routes: tuple[RoutePath, ...] = ()
    # Every reception came through the internet, so no radio is known to have heard it.
    internet_only: bool = False
    # What BunnyUI asked for. Unset for a packet that BunnyUI did not cause.
    operation: str | None = None
    command_id: str | None = None
    by_rule: bool = False
    # When the sender was heard before it appeared again. Unset for the first time ever.
    heard_before: datetime | None = None


@dataclass(frozen=True)
class MovementNode:
    id: str
    name: str


@dataclass(frozen=True)
class MovementPage:
    """Movements from newest to oldest. Pass `cursor` back to read only what is new.

    A page can repeat a movement that another radio heard since, so a client replaces a
    movement with the same ID.
    """

    cursor: str
    movements: tuple[Movement, ...]
    nodes: tuple[MovementNode, ...]
    # More packets were notable than a page holds.
    truncated: bool
