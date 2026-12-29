"""Equal periods for every series, so that signal, battery, and weather share a time axis."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from math import ceil

from bunnyui.domain.analysis import Point
from bunnyui.domain.workspace import TimeRange

HOUR, DAY = timedelta(hours=1), timedelta(days=1)
_ORIGIN = datetime(1970, 1, 1, tzinfo=UTC)


def bucket_length(window: TimeRange) -> timedelta:
    length = window.until - window.since
    if length <= 2 * DAY:
        return HOUR
    return 6 * HOUR if length <= 14 * DAY else DAY


def bucket_points[Value](
    window: TimeRange,
    values: Mapping[datetime, Sequence[Value]],
    combine: Callable[[tuple[Value, ...]], float],
    count: Callable[[tuple[Value, ...]], int] = len,
) -> tuple[Point, ...]:
    """Combine the values of each period. An empty period keeps its place without a value.

    The periods follow UTC hours and days, as weather does, so an hourly amount never moves to
    other hours. The first and the last period can therefore reach past the window. They keep
    their full length, and hold only values from inside the window.
    """
    length = bucket_length(window)
    start = _ORIGIN + (window.since - _ORIGIN) // length * length
    groups: dict[int, list[Value]] = defaultdict(list)
    for at, listed in values.items():
        groups[(at - start) // length].extend(listed)
    found = {index: tuple(listed) for index, listed in groups.items() if listed}
    return tuple(
        Point(
            start + index * length,
            start + (index + 1) * length,
            combine(found[index]) if index in found else None,
            count(found[index]) if index in found else 0,
        )
        for index in range(ceil((window.until - start) / length))
    )
