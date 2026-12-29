"""Traffic rates, reply rates, and repeated activity, each with what it is measured against."""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from bunnyui.domain.analysis import (
    MIN_OCCURRENCES,
    AnalysisError,
    Cycle,
    Exclusion,
    ExclusionReason,
    Fact,
    Limitation,
    Metric,
    Point,
    Series,
    SourceCoverage,
    Subject,
    cycle_slot,
    fact,
    series,
)
from bunnyui.domain.analysis_coverage import COVERAGE_TOLERANCE, collecting_share, measure
from bunnyui.domain.analysis_signal import UNRECORDED, SettingsTimeline, incomparable
from bunnyui.domain.command_routing import DIAGNOSTICS
from bunnyui.domain.rule_definition import RuleError, time_zone
from bunnyui.domain.workspace import Coverage, TimeRange

HOUR, _QUARTER = timedelta(hours=1), timedelta(minutes=15)
RATE_RULE = (
    "Counted receptions while the source collected, divided by the hours in which it collected."
)
RATE_CHANGE_RULE = (
    "Later rate minus earlier rate, for the same source, settings, and receivers. "
    "It is calculated before the two rates are rounded."
)
REPLY_RULE = (
    "Requests that got the requested reply, divided by the sent requests that finished with "
    "a reply or without one. Refused, canceled, and unclear requests are left out."
)
TYPICAL_RULE = (
    "Median number of packets of the usual sources in this hour of the cycle, over the hours "
    "in which every one of them collected."
)
UNUSUAL_RULE = (
    "Packets of the usual sources in one hour that differ from the typical number for that hour "
    "of the cycle by more than four deviations. A deviation is 1.48 times the median distance "
    "from the typical number, and at least the square root of that number and at least one packet."
)
# Collection for a smaller part of an hour does not describe the hour.
USABLE_SHARE = 0.9
# A source that collected for less of the time cannot decide which hours are usable.
USUAL_SHARE = 0.5
UNUSUAL_DEVIATIONS = 4.0
# Scales the median absolute deviation to a standard deviation of normal data.
ROBUST_SCALE = 1.4826


@dataclass(frozen=True)
class SourceActivity:
    source_id: str
    # Every counted reception in the window.
    receptions: int
    # Those that arrived while the source is known to have collected.
    collected: int
    # Who received them, and with which type of evidence.
    receivers: frozenset[tuple[str, str]] = frozenset()


@dataclass(frozen=True)
class ActivityComparison:
    facts: tuple[Fact, ...]
    exclusions: tuple[Exclusion, ...]
    limitations: tuple[Limitation, ...]


def rate_fact(row: SourceActivity, coverage: SourceCoverage, window: TimeRange) -> Fact | None:
    """Relate receptions to collected time. Without any, a rate of zero would be wrong."""
    seconds = coverage.collecting_seconds
    if seconds < HOUR.total_seconds():
        return None
    return fact(
        Metric.RECEPTION_RATE,
        round(row.collected * 3600 / seconds, 2),
        window,
        Subject(source_id=row.source_id),
        samples=row.collected,
        denominator=seconds,
        derivation=RATE_RULE,
    )


def compare_rates(
    before: Mapping[str, SourceActivity],
    after: Mapping[str, SourceActivity],
    baseline_coverage: Iterable[SourceCoverage],
    window_coverage: Iterable[SourceCoverage],
    settings: SettingsTimeline,
    baseline: TimeRange,
    window: TimeRange,
) -> ActivityComparison:
    """Compare each source with itself, while its radio, settings, and receivers stay the same."""
    facts: list[Fact] = []
    exclusions: list[Exclusion] = []
    limits: list[Limitation] = []
    earlier = {row.source_id: row for row in baseline_coverage}
    later = {row.source_id: row for row in window_coverage}
    for id in sorted(earlier.keys() & later.keys()):
        subject = Subject(source_id=id)
        empty = SourceActivity(id, 0, 0)
        rows = before.get(id, empty), after.get(id, empty)
        first = rate_fact(rows[0], earlier[id], baseline)
        second = rate_fact(rows[1], later[id], window)
        facts.extend(item for item in (first, second) if item is not None)
        if first is None or second is None:
            exclusions.append(
                Exclusion(ExclusionReason.NO_COLLECTION, subject, Metric.RECEPTION_RATE_CHANGE)
            )
            continue
        used = settings.throughout(id, baseline) | settings.throughout(id, window)
        reason = incomparable(used)
        # A recorded radio is the receiver itself, so its silence is a value. For other sources,
        # a period without receptions does not say whether the same receivers listened.
        silent = UNRECORDED not in used and not all(row.receivers for row in rows)
        if reason is None and rows[0].receivers != rows[1].receivers and not silent:
            reason = ExclusionReason.RECEIVERS_CHANGED
        if reason is not None:
            exclusions.append(Exclusion(reason, subject, Metric.RECEPTION_RATE_CHANGE))
            continue
        if UNRECORDED in used:
            limits.append(Limitation.SETTINGS_UNRECORDED)
        shares = collecting_share(earlier[id]), collecting_share(later[id])
        if abs(shares[0] - shares[1]) > COVERAGE_TOLERANCE:
            limits.append(Limitation.COVERAGE_DIFFERS)
        per_hour = [
            row.collected * 3600 / coverage.collecting_seconds
            for row, coverage in zip(rows, (earlier[id], later[id]), strict=True)
        ]
        facts.append(
            fact(
                Metric.RECEPTION_RATE_CHANGE,
                round(per_hour[1] - per_hour[0], 2),
                TimeRange(baseline.since, window.until),
                subject,
                samples=first.sample_count + second.sample_count,
                derivation=RATE_CHANGE_RULE,
                parents=(first, second),
            )
        )
    return ActivityComparison(tuple(facts), tuple(exclusions), tuple(dict.fromkeys(limits)))


# Requests and replies


@dataclass(frozen=True)
class Attempt:
    """One request that a radio of this installation sent, and how it finished."""

    at: datetime
    source_id: str
    network_id: str
    node_id: str
    operation: str
    state: str


def reply_facts(attempts: Iterable[Attempt], window: TimeRange) -> tuple[Fact, ...]:
    """Show a reply rate for each source, target, and request type that has attempts.

    Only a diagnostic request asks for a reply. A message ends with an acknowledgment.
    """
    eligible: dict[tuple[str, str, str, str], list[bool]] = defaultdict(list)
    for item in attempts:
        if item.operation in DIAGNOSTICS and item.state in {"completed", "no_response"}:
            key = (item.source_id, item.network_id, item.node_id, item.operation)
            eligible[key].append(item.state == "completed")
    return tuple(
        fact(
            Metric.RESPONSE_RATE,
            round(sum(replies) / len(replies), 4),
            window,
            Subject(
                network_id=network,
                source_id=source,
                node_id=node,
                evidence=operation,
            ),
            samples=sum(replies),
            denominator=len(replies),
            derivation=REPLY_RULE,
        )
        for (source, network, node, operation), replies in sorted(eligible.items())
    )


# Repeated activity


@dataclass(frozen=True)
class HourlyActivity:
    start: datetime
    packets: int


@dataclass(frozen=True)
class ActivityPattern:
    facts: tuple[Fact, ...]
    series: tuple[Series, ...]
    limitations: tuple[Limitation, ...]
    usable_hours: int
    # Hours that were checked for an unusual count.
    checked_hours: int
    # More unusual hours were found than the result can list.
    truncated: bool = False


def usual_sources(
    intervals: Sequence[Coverage], window: TimeRange, sources: Collection[str]
) -> tuple[str, ...]:
    """Find the sources that collected for most of the time since the first one started.

    An installation that is younger than the window has a pattern as soon as its days repeat.
    """
    starts = [max(row.since, window.since) for row in intervals if row.state == "connected"]
    if not starts or min(starts) >= window.until:
        return ()
    known = TimeRange(min(starts), window.until)
    near = [row for row in intervals if row.until > known.since]
    return tuple(
        row.source_id
        for row in measure(near, known, sources)
        if collecting_share(row) >= USUAL_SHARE
    )


def usable_hours(
    intervals: Sequence[Coverage], hours: Iterable[datetime], sources: Collection[str]
) -> frozenset[datetime]:
    """Find the hours in which every usual source collected."""
    if not sources:
        return frozenset()
    by_source: dict[str, list[Coverage]] = {source: [] for source in sources}
    for interval in intervals:
        if interval.source_id in by_source:
            by_source[interval.source_id].append(interval)
    found: set[datetime] = set()
    for start in hours:
        hour = TimeRange(start, start + HOUR)
        near = [
            row
            for rows in by_source.values()
            for row in rows
            if row.since < hour.until and row.until > hour.since
        ]
        if all(collecting_share(row) >= USABLE_SHARE for row in measure(near, hour, sources)):
            found.add(start)
    return frozenset(found)


def local_hours(window: TimeRange, time_zone: str) -> tuple[datetime, ...]:
    """List the starts of the full local hours in a window.

    Some zones are 15, 30, or 45 minutes away from UTC, so their hours start between UTC hours.
    An hour that the clock shows twice, or only in part, belongs to no normal day. It is left out.
    """
    zone = _zone(time_zone)
    start = window.since.replace(minute=0, second=0, microsecond=0)
    steps = [start + index * _QUARTER for index in range((window.until - start) // _QUARTER + 1)]
    return tuple(
        at
        for at in steps
        if at >= window.since and at + HOUR <= window.until and _is_local_hour(at, zone)
    )


def _is_local_hour(start: datetime, zone: ZoneInfo) -> bool:
    first = start.astimezone(zone)
    if first.minute or first.second:
        return False
    for index in range(4):
        local = (start + index * _QUARTER).astimezone(zone)
        if (local.date(), local.hour) != (first.date(), first.hour):
            return False
        if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
            return False
    return True


def activity_pattern(
    hours: Iterable[HourlyActivity],
    usable: Collection[datetime],
    window: TimeRange,
    cycle: Cycle,
    time_zone: str,
    subject: Subject,
    *,
    limit: int,
) -> ActivityPattern:
    """Compare each hour with the same hour of other days, or of other weeks.

    An hour without a packet is a real zero only while every usual source collected.
    The hours start with the local clock, so its changes do not shift the pattern.
    """
    zone = _zone(time_zone)
    counts = {row.start: row.packets for row in hours}
    places: dict[int, list[tuple[datetime, int]]] = defaultdict(list)
    for start in sorted(usable):
        places[_place(start, cycle, zone)].append((start, counts.get(start, 0)))
    size = 24 if cycle == "day" else 168
    typical = {
        place: median(count for _, count in rows)
        for place, rows in places.items()
        if len(rows) >= MIN_OCCURRENCES
    }
    first = window.since
    shape = series(
        Metric.TYPICAL_PACKETS,
        (
            # The hours of a cycle have no date, so the first cycle of the window names them.
            Point(
                first + place * HOUR,
                first + (place + 1) * HOUR,
                float(typical[place]) if place in typical else None,
                len(places.get(place, ())),
            )
            for place in range(size)
        ),
        subject,
        derivation=f"{TYPICAL_RULE} Hours are local time in {time_zone}.",
    )
    limits = [Limitation.OBSERVED_ONLY, Limitation.NOT_LOSS]
    if len(typical) < size:
        limits.append(Limitation.HISTORY_TOO_SHORT)
    if not typical:
        return ActivityPattern((), (shape,), tuple(limits), len(usable), 0)
    limits.append(Limitation.MANY_COMPARISONS)
    ordered = sorted(typical, key=lambda place: (-typical[place], place))
    facts = [
        fact(
            Metric.TYPICAL_PACKETS,
            float(typical[place]),
            window,
            subject,
            samples=len(places[place]),
            derivation=f"{TYPICAL_RULE} Hours are local time in {time_zone}.",
            slot=cycle_slot(place, cycle),
        )
        # The busiest and the quietest hours describe the shape of the cycle.
        for place in dict.fromkeys((*ordered[:3], *ordered[-3:]))
    ]
    unusual = sorted(
        (entry for place, value in typical.items() for entry in _unusual(places[place], value)),
        key=lambda entry: (-entry[2], entry[0]),
    )
    facts.extend(
        fact(
            Metric.PACKETS_IN_HOUR,
            float(count),
            TimeRange(start, start + HOUR),
            subject,
            samples=count,
            derivation=(
                f"{UNUSUAL_RULE} The typical number is {typical[_place(start, cycle, zone)]:g}. "
                f"Hours are local time in {time_zone}."
            ),
            slot=cycle_slot(_place(start, cycle, zone), cycle),
        )
        for start, count, _ in unusual[:limit]
    )
    checked = sum(len(places[place]) for place in typical)
    return ActivityPattern(
        tuple(facts), (shape,), tuple(limits), len(usable), checked, len(unusual) > limit
    )


def _unusual(
    rows: Sequence[tuple[datetime, int]], typical: float
) -> Iterable[tuple[datetime, int, float]]:
    """Measure distances in robust deviations. A count of a few packets always varies."""
    deviation = ROBUST_SCALE * median(abs(count - typical) for _, count in rows)
    scale = max(deviation, typical**0.5, 1.0)
    for start, count in rows:
        distance = abs(count - typical) / scale
        if distance > UNUSUAL_DEVIATIONS:
            yield start, count, distance


def _zone(name: str) -> ZoneInfo:
    try:
        return time_zone(name)
    except RuleError as error:
        raise AnalysisError("invalid_time_zone") from error


def _place(start: datetime, cycle: Cycle, zone: ZoneInfo) -> int:
    local = start.astimezone(zone)
    return local.hour if cycle == "day" else local.weekday() * 24 + local.hour
