"""Measure how long each source collected, without counting any instant twice."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import pairwise

from bunnyui.domain.analysis import Limitation, SourceCoverage
from bunnyui.domain.workspace import Coverage, TimeRange

# A gap outranks a limit, then uncertainty, then a connection, as in the summaries.
_RANK = {"gap": 3, "limited": 2, "unknown": 1, "connected": 0}
# A limited source still collects.
_COLLECTING = frozenset({"connected", "limited"})
_SECOND = timedelta(seconds=1)
# Two periods with a larger difference in collected time cannot compare totals.
COVERAGE_TOLERANCE = 0.1


def measure(
    intervals: Iterable[Coverage],
    window: TimeRange,
    sources: Iterable[str],
    dropped: Mapping[str, int] | None = None,
) -> tuple[SourceCoverage, ...]:
    """Add up the states of each source. Time that no interval describes is unknown.

    `dropped` holds the losses that already belong to this window.
    """
    losses = dropped or {}
    by_source = _by_source(intervals, sources)
    return tuple(
        _source(id, rows, window, losses.get(id, 0)) for id, rows in sorted(by_source.items())
    )


def collecting_times(
    intervals: Iterable[Coverage], window: TimeRange, sources: Iterable[str]
) -> dict[str, tuple[TimeRange, ...]]:
    """List when each source collected. These times add up to its collecting seconds."""
    found: dict[str, tuple[TimeRange, ...]] = {}
    for id, rows in _by_source(intervals, sources).items():
        merged: list[TimeRange] = []
        for since, until, state in _states(rows, window):
            if state not in _COLLECTING:
                continue
            if merged and merged[-1].until == since:
                merged[-1] = TimeRange(merged[-1].since, until)
            else:
                merged.append(TimeRange(since, until))
        found[id] = tuple(merged)
    return found


def _by_source(intervals: Iterable[Coverage], sources: Iterable[str]) -> dict[str, list[Coverage]]:
    found: dict[str, list[Coverage]] = {source: [] for source in sources}
    for interval in intervals:
        if interval.source_id in found:
            found[interval.source_id].append(interval)
    return found


def _source(id: str, rows: Sequence[Coverage], window: TimeRange, dropped: int) -> SourceCoverage:
    spent = dict.fromkeys(_RANK, timedelta(0))
    for since, until, state in _states(rows, window):
        spent[state] += until - since
    # The collecting time is rounded once, so a change between its two states loses no second.
    collecting = (spent["connected"] + spent["limited"]) // _SECOND
    connected, gap = spent["connected"] // _SECOND, spent["gap"] // _SECOND
    # The remainder keeps the total exact.
    unknown = (window.until - window.since) // _SECOND - collecting - gap
    return SourceCoverage(id, connected, collecting - connected, gap, unknown, dropped)


def _states(
    rows: Sequence[Coverage], window: TimeRange
) -> Iterable[tuple[datetime, datetime, str]]:
    clipped = [
        (max(row.since, window.since), min(row.until, window.until), row.state)
        for row in rows
        if row.since < window.until and row.until > window.since
    ]
    edges = sorted(
        {window.since, window.until, *(at for since, until, _ in clipped for at in (since, until))}
    )
    starts = sorted(clipped)
    active: list[tuple[datetime, str]] = []
    position = 0
    for since, until in pairwise(edges):
        while position < len(starts) and starts[position][0] <= since:
            active.append((starts[position][1], starts[position][2]))
            position += 1
        active = [entry for entry in active if entry[0] > since]
        state = max((entry[1] for entry in active), key=_RANK.__getitem__, default="unknown")
        yield since, until, state


def limitations(coverage: Iterable[SourceCoverage]) -> tuple[Limitation, ...]:
    rows = tuple(coverage)
    found: list[Limitation] = []
    if any(row.gap_seconds or row.unknown_seconds for row in rows):
        found.append(Limitation.COLLECTION_GAPS)
    if any(row.limited_seconds for row in rows):
        found.append(Limitation.COLLECTION_LIMITED)
    if any(row.dropped for row in rows):
        found.append(Limitation.OBSERVATIONS_LOST)
    return tuple(found)


def collecting_share(row: SourceCoverage) -> float:
    return row.collecting_seconds / row.total_seconds if row.total_seconds else 0.0
