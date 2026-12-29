"""Pure pacing calculations over persisted send times.

These intervals are minimums for every caller of one physical radio, so they are not
configurable. A longer automation cooldown is a separate named check that a rule applies
before it creates a command. It never replaces or relabels a limit here.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.command_routing import (
    MESSAGES,
    CommandError,
    CommandRadio,
    CommandTarget,
    Operation,
    require_time,
)

# The firmware limit for position and telemetry. BunnyUI applies it between any two sends
# of one radio, which also covers requests that have no documented limit of their own.
RADIO_INTERVAL = timedelta(seconds=10)
TRACEROUTE_INTERVAL = timedelta(seconds=30)
# The firmware limit for text. A tapback is a text packet too.
MESSAGE_INTERVAL = timedelta(seconds=2)
# The target ignores a second request within this time, whichever radio sent the first.
NEIGHBOR_TARGET_INTERVAL = timedelta(minutes=3)


class PacingLimit(StrEnum):
    """The limit that sets the earliest send time, for a visible reason."""

    RADIO = "radio"
    TRACEROUTE = "traceroute"
    NEIGHBOR_TARGET = "neighbor_target"


@dataclass(frozen=True)
class Pacing:
    """The persisted send times that apply to one physical radio and one target.

    Load the radio times by `physical_id` alone, across every source, network, caller,
    and generation. Load the neighbor time by target, across every radio. An empty value
    is correct only when storage has no earlier send.
    """

    physical_id: str
    network_id: str
    target_id: str
    last_send_at: datetime | None = None
    last_traceroute_at: datetime | None = None
    last_neighbor_request_at: datetime | None = None

    def __post_init__(self) -> None:
        for value in (self.last_send_at, self.last_traceroute_at, self.last_neighbor_request_at):
            if value is not None:
                require_time(value)

    def applies_to(self, radio: CommandRadio, target: CommandTarget) -> bool:
        return (self.physical_id, self.network_id, self.target_id) == (
            radio.physical_id,
            target.network_id,
            target.native_id,
        )


@dataclass(frozen=True)
class PacingDecision:
    # The time to show and store. It is the present when no limit applies.
    earliest_at: datetime
    limit: PacingLimit | None = None

    @property
    def allowed(self) -> bool:
        return self.limit is None


class PacingRefused(CommandError):
    """The send is too early. The command stays queued until the decision's time."""

    def __init__(self, decision: PacingDecision) -> None:
        self.decision = decision
        super().__init__("pacing_not_elapsed", 429)


def next_send(pacing: Pacing, operation: Operation, now: datetime) -> PacingDecision:
    """Return the earliest permitted send and the limit that sets it."""
    require_time(now)
    # A message still leaves the longer interval before the next request, but a person who
    # waits for an answer does not wait for the request interval first.
    interval = MESSAGE_INTERVAL if operation in MESSAGES else RADIO_INTERVAL
    limits: list[tuple[PacingLimit, datetime | None, timedelta]] = [
        (PacingLimit.RADIO, pacing.last_send_at, interval)
    ]
    # Equality also covers an operation that storage returned as plain text.
    if operation == Operation.TRACEROUTE:
        limits.append((PacingLimit.TRACEROUTE, pacing.last_traceroute_at, TRACEROUTE_INTERVAL))
    if operation == Operation.REQUEST_NEIGHBOR_INFO:
        last_request = pacing.last_neighbor_request_at
        limits.append((PacingLimit.NEIGHBOR_TARGET, last_request, NEIGHBOR_TARGET_INTERVAL))
    decision = PacingDecision(now)
    for limit, previous, interval in limits:
        if previous is not None and previous + interval > decision.earliest_at:
            decision = PacingDecision(previous + interval, limit)
    return decision


def record_send(pacing: Pacing, operation: Operation, at: datetime) -> Pacing:
    """Restart the intervals of an operation, after a dispatch or a rate refusal.

    Times never move backward, so a late record cannot shorten a wait.
    """
    require_time(at)
    recorded = replace(pacing, last_send_at=_later(pacing.last_send_at, at))
    if operation == Operation.TRACEROUTE:
        return replace(recorded, last_traceroute_at=_later(pacing.last_traceroute_at, at))
    if operation == Operation.REQUEST_NEIGHBOR_INFO:
        return replace(
            recorded, last_neighbor_request_at=_later(pacing.last_neighbor_request_at, at)
        )
    return recorded


def _later(previous: datetime | None, at: datetime) -> datetime:
    return at if previous is None else max(previous, at)
