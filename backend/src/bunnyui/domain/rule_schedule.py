"""When a scheduled rule runs next, without ever running a missed occurrence.

Fixed intervals advance by elapsed UTC time. Wall-clock schedules follow a named time
zone: a time that occurs twice runs once, and a time that a transition skips runs at the
transition.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from bunnyui.domain.command_routing import require_time
from bunnyui.domain.rule_definition import (
    ClockTrigger,
    IntervalTrigger,
    RuleError,
    local_time,
    time_zone,
)

# A later run than this missed its time, because the worker was stopped or could not keep up.
LATE_LIMIT = timedelta(seconds=60)
# Clock synchronization makes small backward corrections, which change nothing.
CLOCK_TOLERANCE = timedelta(seconds=5)

type Schedule = IntervalTrigger | ClockTrigger


def _transition(low: datetime, high: datetime, zone: ZoneInfo) -> datetime:
    """Find the instant between two UTC times at which the zone's offset changes."""
    before = low.astimezone(zone).utcoffset()
    while high - low > timedelta(seconds=1):
        middle = (low + (high - low) / 2).replace(microsecond=0)
        if middle <= low:
            break
        if middle.astimezone(zone).utcoffset() == before:
            low = middle
        else:
            high = middle
    return high


def local_instant(day: date, at: time, zone: ZoneInfo) -> datetime:
    """Return the one UTC instant at which a local time of day runs on a date."""
    wall = datetime.combine(day, at)
    first = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if first.astimezone(zone).replace(tzinfo=None) == wall:
        # An ordinary time, or the first of two occurrences.
        return first
    # The time does not exist. The two readings of it surround the transition.
    second = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    return _transition(min(first, second), max(first, second), zone)


def _next_clock(trigger: ClockTrigger, after: datetime) -> datetime:
    zone = time_zone(trigger.timezone)
    hour, minute = local_time(trigger.at)
    start = after.astimezone(zone).date() - timedelta(days=1)
    # A week always holds a permitted day. The extra days cover the date change.
    for offset in range(10):
        day = start + timedelta(days=offset)
        if day.weekday() in trigger.days:
            instant = local_instant(day, time(hour, minute), zone)
            if instant > after:
                return instant
    raise RuleError("day_required")


def next_occurrence(trigger: Schedule, after: datetime, *, previous: datetime | None) -> datetime:
    """Return the first occurrence that is later than `after`.

    An interval keeps the rhythm of its `previous` occurrence, however many it missed. It
    starts one full interval after it is enabled.
    """
    require_time(after)
    if isinstance(trigger, ClockTrigger):
        return _next_clock(trigger, after)
    every = timedelta(seconds=trigger.every_seconds)
    if previous is None:
        return after + every
    if previous > after:
        return previous
    return previous + every * ((after - previous) // every + 1)


@dataclass(frozen=True)
class Due:
    """What to do about a cursor: run now, or record one missed run."""

    missed: bool
    next_at: datetime


def check_due(trigger: Schedule, scheduled_at: datetime, now: datetime) -> Due | None:
    """Decide about one cursor. However long the delay was, the result is a single run."""
    if now < scheduled_at:
        return None
    return Due(
        missed=now - scheduled_at > LATE_LIMIT,
        next_at=next_occurrence(trigger, now, previous=scheduled_at),
    )


def clock_stepped_back(now: datetime, latest_seen: datetime | None) -> bool:
    return latest_seen is not None and latest_seen - now > CLOCK_TOLERANCE
