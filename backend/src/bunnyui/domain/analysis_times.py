"""Dates and clock times in the text of an answer, against the cited evidence.

A date is checked against the value that it stands beside. A period includes its start and
excludes its end, so a day that ends at midnight does not contain the next date.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from bunnyui.domain.analysis import Fact, Metric, Point, Series
from bunnyui.domain.analysis_evidence import SLOTS, Evidence, Item, moment, time_of, window_of
from bunnyui.domain.analysis_passages import (
    PLACEHOLDER,
    TIME_PARTS,
    Claim,
    Passage,
    claims,
    clauses,
    in_turn,
    words,
)
from bunnyui.domain.workspace import TimeRange

_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip
_MONTH_NUMBERS = {name[:3]: number for number, name in enumerate(_MONTHS, 1)}
_STAMP = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2})?Z?)?")
_MONTH = rf"(?P<month>{words(f'{name[:3]}(?:{name[3:]})?' for name in _MONTHS)})\.?"
_DAYS = (
    r"(?P<first>\d{1,2})(?:st|nd|rd|th)?"
    r"(?:\s?(?P<join>to|and|-|\u2013)\s?(?P<last>\d{1,2})(?:st|nd|rd|th)?)?"
)
# "August 3", "Aug 3 to 5, 2026", "3 August", and "3-5 August 2026".
_NAMED_DAYS = tuple(
    re.compile(rf"\b{order}(?:,?\s+(?P<year>\d{{4}}))?\b")
    for order in (rf"{_MONTH}\s+{_DAYS}(?![\d:])", rf"{_DAYS}\s+{_MONTH}")
)
_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})(?=Z?\b)")
_LOCAL = re.compile(
    r"\b(?:local|your own) (?:time|hours?|morning|afternoon|evening|night)\b", re.IGNORECASE
)
# "03:00 local time", "18:00 in your local time", and "the local hour 03:00"
_LOCAL_CLOCK = re.compile(
    r"(?:\d:\d\d|\]\])(?:(?!\bnot\b)[^.;\d]){0,40}?\blocal\b|\blocal (?:time|hours?)\W+\d",
    re.IGNORECASE,
)
_OTHER_CLOCK = re.compile(
    r"\b(?:differs?|differ from|convert\w*|offset|translat\w+)\b", re.IGNORECASE
)
_ELSEWHERE = re.compile(r"\b(?:another|a different) (?:time|hour)\b", re.IGNORECASE)
_ISSUED = re.compile(r"(?<!\.)\bissued?\b", re.IGNORECASE)
_AFTER_ISSUE = re.compile(r"\[\[|\bfor\b|,\s(?:over|from|which|it)\b", re.IGNORECASE)
_ENDS = re.compile(r"\b(?:until|till|to|before|by|and|through)\s*$|[-\u2013]\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Mention:
    """A value in a clause, with every cited item that it can come from."""

    start: int
    end: int
    items: tuple[tuple[str, Item], ...]
    # The number that a model wrote by itself. A placeholder has none.
    literal: float | None = None
    tolerance: float = 0.0


@dataclass(frozen=True)
class _Time:
    start: int
    end: int
    clock: str
    ends: bool


@dataclass(frozen=True)
class _When:
    """The dates and clock times that a clause gives for one value."""

    days: tuple[_Day, ...]
    clocks: tuple[_Time, ...]


@dataclass(frozen=True)
class _Day:
    start: int
    end: int
    day: date | None
    at: datetime | None = None
    # The end of a range can name the day on which a period stops.
    closes: bool = False


def without_times(text: str, windows: Sequence[TimeRange]) -> str:
    """Blank out dates and clock times, so that only other numbers remain in their places."""
    for found in (_days(text, windows), _clocks(text)):
        for item in found:
            text = text[: item.start] + " " * (item.end - item.start) + text[item.end :]
    return text


def stated_hours(text: str) -> set[float]:
    """The time between two clock times of a text, so that "12:00 to 18:00" is also six hours."""
    clocks = [int(match[1]) + int(match[2]) / 60 for match in _CLOCK.finditer(text)]
    return {(second - first) % 24 for first in clocks for second in clocks if first != second}


def times_fit(
    passage: Passage,
    evidence: Evidence,
    windows: Sequence[TimeRange],
    mentions: Callable[[str], Sequence[Mention]],
) -> bool:
    described: list[Fact | Series] = []
    for clause in clauses(passage.text):
        listed = mentions(clause)
        described = _forecasts(item for near in listed for _, item in near.items) or described
        rest = _without_issue(
            clause, listed, described or _forecasts(passage.cited.values()), passage
        )
        if rest is None or (not passage.advice and _is_local(clause)):
            return False
        if not _clause_fits(rest, listed, passage, evidence, windows):
            return False
    return True


def _clause_fits(
    clause: str,
    listed: Sequence[Mention],
    passage: Passage,
    evidence: Evidence,
    windows: Sequence[TimeRange],
) -> bool:
    # "I did not check August 9" states nothing about that day.
    days = [
        day
        for day in _days(clause, windows)
        if listed or not Claim(clause, day.start, day.end).open
    ]
    clocks = list(_clocks(clause))
    bound = _bound(days, clocks, listed)
    if bound:
        return all(
            any(_item_fits(entry, near, when, passage, evidence, windows) for entry in near.items)
            for when, near in bound
        )
    return all(
        _day_fits(day, _nearest(day, listed), passage, evidence, windows) for day in days
    ) and _clocks_known(clocks, passage, evidence, windows)


def named_days(text: str, windows: Sequence[TimeRange]) -> list[date]:
    return [item.day for item in _days(text, windows) if item.day is not None]


def on_day(day: date, window: TimeRange) -> bool:
    return _covered(day, [window])


def _is_local(clause: str) -> bool:
    """Whether a clause calls the hours of the evidence local, and does not only compare them."""
    if _OTHER_CLOCK.search(clause):
        return False
    attached = _LOCAL_CLOCK.search(clause) is not None
    return any(
        not claim.open
        and (attached or not (claim.denied or claim.possible or _ELSEWHERE.search(clause)))
        for claim in claims(_LOCAL, clause)
    )


# Dates


def _days(text: str, windows: Sequence[TimeRange]) -> Iterator[_Day]:
    for match in _STAMP.finditer(text):
        year, month, day, hour, minute = match.groups()
        try:
            at = datetime(
                int(year), int(month), int(day), int(hour or 0), int(minute or 0), tzinfo=UTC
            )
        except ValueError:
            yield _Day(*match.span(), None)
            continue
        closes = _ENDS.search(text[: match.start()]) is not None
        yield _Day(*match.span(), at.date(), at if hour is not None else None, closes)
    years = sorted({window.until.year for window in windows}, reverse=True)
    for pattern in _NAMED_DAYS:
        for match in pattern.finditer(text):
            yield from _named(match, years, windows)


def _named(match: re.Match[str], years: list[int], windows: Sequence[TimeRange]) -> Iterator[_Day]:
    month = _MONTH_NUMBERS[match["month"][:3]]
    listed = [int(match["year"])] if match["year"] else years

    def named(day: str) -> date | None:
        found = [_date(year, month, int(day)) for year in listed]
        covered = [item for item in found if item is not None and _covered(item, windows)]
        return next(iter(covered or found), None)

    yield _Day(*match.span("first" if match["last"] else 0), named(match["first"]))
    if match["last"] is None:
        return
    last = named(match["last"])
    starts_with_month = match.start("month") == match.start()
    if match["join"] == "and" and starts_with_month and not _covered(last, windows, closes=True):
        # "120 on Aug 4 and 48 on Aug 3": the second number is a value.
        return
    yield _Day(*match.span("last"), last, closes=match["join"] != "and")


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _covered(day: date | None, windows: Iterable[TimeRange], *, closes: bool = False) -> bool:
    if day is None:
        return False
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return any(
        window.since < start + timedelta(days=1)
        and (start < window.until or start == window.since or (closes and start == window.until))
        for window in windows
    )


def _bound(
    days: Sequence[_Day], clocks: Sequence[_Time], mentions: Sequence[Mention]
) -> list[tuple[_When, Mention]]:
    """Bind times to the values that they belong to, or return nothing when the order is unclear."""
    if not (days or clocks) or not mentions:
        return []
    if len(mentions) == 1:
        return [(_When(tuple(days), tuple(clocks)), mentions[0])]
    first = mentions[0].start
    # "On August 4 the median was 8 dB at 10:00 and 2 dB at 12:00": the date belongs to both.
    shared = [day for day in days if day.start < first]
    if not clocks or clocks[0].start < first:
        shared = []
    times = sorted(
        [*(day for day in days if day not in shared), *clocks], key=lambda item: item.start
    )
    groups: list[list[_Day | _Time]] = []
    edge = -1
    for item in times:
        passed = sum(1 for near in mentions if near.start < item.start)
        if passed != edge:
            groups.append([])
        groups[-1].append(item)
        edge = passed
    turns = in_turn(
        [(group[0].start, group) for group in groups], [(near.start, near) for near in mentions]
    )
    return [
        (
            _When(
                tuple(item for item in group if isinstance(item, _Day)) or tuple(shared),
                tuple(item for item in group if isinstance(item, _Time)),
            ),
            near[0],
        )
        for group, near in turns
        if len(near) == 1
    ]


def _item_fits(
    entry: tuple[str, Item],
    near: Mention,
    when: _When,
    passage: Passage,
    evidence: Evidence,
    windows: Sequence[TimeRange],
) -> bool:
    name, item = entry
    if isinstance(item, Series) and near.literal is not None:
        return _point_fits(name, near, when, evidence)
    own = Mention(near.start, near.end, (entry,))
    if not all(_day_fits(day, own, passage, evidence, windows) for day in when.days):
        return False
    if len(when.clocks) == 1:
        return when.clocks[0].clock in _known_clocks([entry], evidence)
    return _clocks_known(when.clocks, passage, evidence, windows)


def _day_fits(
    day: _Day,
    near: Mention | None,
    passage: Passage,
    evidence: Evidence,
    windows: Sequence[TimeRange],
) -> bool:
    if near is not None:
        windows = [window_of(item) for _, item in near.items]
    if day.at is None:
        return _covered(day.day, windows, closes=day.closes)
    # A time inside of a series is one that the model received with it.
    inside = (
        edge
        for name in passage.cited
        for point in evidence.points(name)
        for edge in (point.since, point.until)
    )
    edges = (edge for window in windows for edge in (window.since, window.until))
    return any(
        _minute(edge) == day.at for edge in (*edges, *_edges(passage.cited.items()), *inside)
    )


def _nearest(day: _Day, mentions: Sequence[Mention]) -> Mention | None:
    """Return the last value before a date, or else the first one after it."""
    before = [item for item in mentions if item.end <= day.start]
    return before[-1] if before else next(iter(mentions), None)


def _edges(items: Iterable[tuple[str, Item]]) -> Iterator[datetime]:
    for _, item in items:
        window = window_of(item)
        yield from (window.since, window.until)


def _minute(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(second=0, microsecond=0)


# The time at which a forecast was issued


def _forecasts(items: Iterable[Item]) -> list[Fact | Series]:
    return [
        item
        for item in items
        if isinstance(item, Fact | Series) and time_of(item, "issued") is not None
    ]


def _without_issue(
    clause: str, listed: Sequence[Mention], described: Sequence[Fact | Series], passage: Passage
) -> str | None:
    """Check and blank out the issue times, or return None when one is wrong.

    The start of a period is no issue time, even if both are often the same. A time belongs to
    the forecast whose value stands beside it, or to the one that the text described last.
    """
    found = list(_ISSUED.finditer(clause))
    if not found or not described:
        return clause
    values = [(near.start, near) for near in listed if _forecasts(item for _, item in near.items)]
    turns = in_turn([(word.start(), word) for word in found], values)
    for word in reversed(found):
        own = [
            item
            for label, near in turns
            if label is word
            for item in _forecasts(item for value in near for _, item in value.items)
        ]
        rest = _without_one_issue(clause, word, own or described, passage)
        if rest is None:
            return None
        clause = rest
    return clause


def _without_one_issue(
    clause: str, word: re.Match[str], forecasts: Sequence[Fact | Series], passage: Passage
) -> str | None:
    issued = {
        _minute(at)
        for item in forecasts
        for at in (time_of(item, "issued"), time_of(item, "last_issued"))
        if at is not None
    }
    # Only what follows the word up to the next value is the issue time.
    end = _AFTER_ISSUE.search(clause, word.end())
    stop = end.start() if end is not None else len(clause)
    beside = PLACEHOLDER.match(clause, stop)
    if beside is not None and beside[2] in TIME_PARTS and beside[1] in passage.cited:
        at = time_of(passage.cited[beside[1]], beside[2])
        if at is None or _minute(at) not in issued:
            return None
    after = clause[word.end() : stop]
    fits = all(
        day.at in issued if day.at is not None else day.day in {at.date() for at in issued}
        for day in _days(after, [TimeRange(at, at) for at in issued])
    ) and all(item.clock in {_clock(at) for at in issued} for item in _clocks(after))
    return clause[: word.end()] + " " * len(after) + clause[stop:] if fits else None


# Clock times


def _clocks(text: str) -> Iterator[_Time]:
    stamps = [match.span() for match in _STAMP.finditer(text)]
    for match in _CLOCK.finditer(text):
        if not any(start <= match.start() < end for start, end in stamps):
            clock = f"{int(match[1]):02d}:{match[2]}"
            yield _Time(*match.span(), clock, _ENDS.search(text[: match.start()]) is not None)


def _clocks_known(
    clocks: Sequence[_Time], passage: Passage, evidence: Evidence, windows: Sequence[TimeRange]
) -> bool:
    if not clocks:
        return True
    known = _known_clocks(passage.cited.items(), evidence)
    known |= {_clock(edge) for window in windows for edge in (window.since, window.until)}
    ends = _hour_ends(item for _, item in passage.cited.items())
    return all(item.clock in known or (item.ends and item.clock in ends) for item in clocks)


def _hour_ends(items: Iterable[Item]) -> set[str]:
    """When the cited hours of a day end, so that "18:00 to 21:00" covers the one at 20:00."""
    starts = [int(item.slot[-5:-3]) for item in items if isinstance(item, Fact) and item.slot]
    return {f"{(start + 1) % 24:02d}:00" for start in starts}


def _known_clocks(items: Iterable[tuple[str, Item]], evidence: Evidence) -> set[str]:
    known: set[str] = set()
    for name, item in items:
        if isinstance(item, Fact) and item.slot in SLOTS:
            known.add(item.slot[-5:])
            if item.metric is Metric.TYPICAL_PACKETS:
                continue
        if isinstance(item, Series) and item.metric is Metric.TYPICAL_PACKETS:
            known |= {slot for slot in SLOTS if len(slot) == 5}
            continue
        known |= {_clock(edge) for edge in _edges([(name, item)])}
        if isinstance(item, Series):
            points = evidence.points(name)
            known |= {_clock(edge) for point in points for edge in (point.since, point.until)}
    return known


def _point_fits(name: str, near: Mention, when: _When, evidence: Evidence) -> bool:
    """Whether one received point of a series has the value, the day, and the hours of a clause."""
    item = evidence.items[name]
    cyclic = isinstance(item, Series) and item.metric is Metric.TYPICAL_PACKETS
    exact = [day for day in when.days if day.at is not None]
    # The points of a typical day stand for its hours, and have no date.
    named = [] if cyclic else [day for day in when.days if day.at is None and day.day is not None]
    points = [point for point in evidence.points(name) if _on_named_day(point, named)]
    literal = near.literal if near.literal is not None else 0.0

    def fits(point: Point) -> bool:
        return point.value is not None and abs(point.value - literal) <= near.tolerance

    if not all(
        any(
            fits(point) and _minute(point.until if day.closes else point.since) == day.at
            for point in points
        )
        for day in exact
    ):
        return False
    starts = [item.clock for item in when.clocks if not item.ends]
    ends = [item.clock for item in when.clocks if item.ends]
    if starts and ends:
        first = next((n for n, point in enumerate(points) if _clock(point.since) == starts[0]), -1)
        last = next(
            (n for n, point in enumerate(points) if n >= first and _clock(point.until) == ends[-1]),
            -1,
        )
        inside = [point for point in points[first : last + 1] if point.value is not None]
        return first >= 0 and last >= 0 and bool(inside) and all(map(fits, inside))
    return (
        any(map(fits, points))
        and all(
            any(fits(point) and _clock(point.since) == clock for point in points)
            for clock in starts
        )
        and all(
            any(fits(point) and _clock(point.until) == clock for point in points) for clock in ends
        )
    )


def _on_named_day(point: Point, named: Sequence[_Day]) -> bool:
    if not named:
        return True
    window = TimeRange(point.since, point.until)
    days = [day.day for day in named if day.day is not None]
    if any(day.closes for day in named):
        first, last = min(days), max(days)
        return first <= point.since.astimezone(UTC).date() <= last
    return any(_covered(day, [window]) for day in days)


def _clock(value: datetime) -> str:
    return moment(value)[11:16]
