"""Signal evidence of directed links: distinct observations, medians, and changes.

One group holds observations with the same ends, reporter, source, evidence type, radio, and
radio settings. Nothing here joins two groups, because their values would not be comparable.
"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import combinations, pairwise
from statistics import median, quantiles

from bunnyui.domain.analysis import (
    MIN_SIGNAL_SAMPLES,
    Exclusion,
    ExclusionReason,
    Fact,
    Metric,
    Series,
    Subject,
    fact,
    series,
)
from bunnyui.domain.analysis_series import bucket_points
from bunnyui.domain.workspace import TimeRange
from bunnyui.domain.workspace_rules import REPORTED_NEIGHBOR, SampleFold, cache_horizon

MEDIAN_RULE = (
    "Median of the known SNR values, one per distinct observation. "
    "A neighbor report that can repeat a cached value does not count again."
)
CHANGE_RULE = "Later median minus earlier median, for the same link, source, and settings."


@dataclass(frozen=True, slots=True)
class LinkSample:
    observed_at: datetime
    network_id: str
    transmitter: str
    receiver: str
    reporter: str
    source_id: str
    evidence: str
    snr_db: float | None
    report_interval_seconds: int | None = None


@dataclass(frozen=True)
class SettingsRecord:
    """The radio of a source and its settings from this time on."""

    source_id: str
    since: datetime
    # The name of the preset. Custom settings have none.
    settings: str | None
    radio: str | None = None
    # Equal keys mean equal settings, and None means unknown. No result contains a key.
    key: str | None = None

    @property
    def setup(self) -> RadioSetup:
        return RadioSetup(self.radio, self.settings, self.key)


@dataclass(frozen=True)
class RadioSetup:
    """The radio that a source used, and its settings. Without a record, all of it is unknown."""

    radio: str | None = None
    settings: str | None = None
    key: str | None = None


UNRECORDED = RadioSetup()


def settings_differ(first: RadioSetup, second: RadioSetup) -> bool:
    """Say whether two settings certainly differ. A name without a key does not prove it."""
    return _differ(first.key, second.key)


def _differ(first: str | None, second: str | None) -> bool:
    return first is not None and second is not None and first != second


class SettingsTimeline:
    """Answers which settings a source had. Time before the first record is unknown."""

    def __init__(self, records: Iterable[SettingsRecord]) -> None:
        self._records: dict[str, list[SettingsRecord]] = defaultdict(list)
        for record in sorted(records, key=lambda record: record.since):
            self._records[record.source_id].append(record)

    def at(self, source_id: str, when: datetime) -> RadioSetup:
        records = self._records.get(source_id, [])
        place = bisect_right(records, when, key=lambda record: record.since)
        return records[place - 1].setup if place else UNRECORDED

    def throughout(self, source_id: str, window: TimeRange) -> frozenset[RadioSetup]:
        """List every radio and setting during a window. More than one means a change."""
        records = self._records.get(source_id, [])
        place = bisect_right(records, window.since, key=lambda record: record.since)
        return frozenset(
            (
                self.at(source_id, window.since),
                *(record.setup for record in records[place:] if record.since < window.until),
            )
        )

    def changes(self, window: TimeRange) -> tuple[tuple[SettingsRecord, SettingsRecord], ...]:
        """List each change inside a window with the record before it."""
        return tuple(
            (before, after)
            for records in self._records.values()
            for before, after in pairwise(records)
            if window.since <= after.since < window.until
        )


def incomparable(used: Collection[RadioSetup]) -> ExclusionReason | None:
    """Say why the radios and settings of two periods do not allow a comparison.

    A source that never recorded any can be compared, and the result names that limit.
    """
    if any(
        settings_differ(first, second) or _differ(first.radio, second.radio)
        for first, second in combinations(used, 2)
    ):
        return ExclusionReason.SETTINGS_CHANGED
    if set(used) != {UNRECORDED} and (len(used) > 1 or any(setup.key is None for setup in used)):
        return ExclusionReason.SETTINGS_UNKNOWN
    return None


@dataclass(frozen=True)
class SignalGroup:
    subject: Subject
    # What the source used. It separates groups, and a result shows only the name of a preset.
    setup: RadioSetup
    # Distinct observations, including those without a known value.
    samples: int
    known: tuple[tuple[datetime, float], ...]
    # Reports that can repeat a cached value. They are evidence, but not new samples.
    repeats: int
    first_at: datetime
    last_at: datetime

    @property
    def values(self) -> list[float]:
        return [value for _, value in self.known]


type GroupKey = tuple[Subject, RadioSetup]


def group_samples(
    samples: Iterable[LinkSample],
    settings: SettingsTimeline,
    since: datetime,
    detail_floor: datetime | None = None,
) -> dict[GroupKey, SignalGroup]:
    """Group the observations from `since` on.

    Earlier neighbor reports only decide whether a later one can repeat a cached value. A first
    report soon after the detail floor can repeat a removed one, so it does not count.
    """
    folds: dict[Subject, SampleFold] = defaultdict(SampleFold)
    rows: dict[GroupKey, list[tuple[LinkSample, bool]]] = defaultdict(list)
    for sample in sorted(samples, key=lambda sample: sample.observed_at):
        link = Subject(
            network_id=sample.network_id,
            source_id=sample.source_id,
            transmitter=sample.transmitter,
            receiver=sample.receiver,
            reporter=sample.reporter,
            evidence=sample.evidence,
        )
        # The cache belongs to the reporter, so it outlives a change of this source's radio.
        repeated = False
        if sample.evidence == REPORTED_NEIGHBOR and sample.snr_db is not None:
            first = link not in folds
            repeated = not folds[link].add(
                sample.observed_at, sample.snr_db, sample.report_interval_seconds
            ) or (first and detail_floor is not None and _reaches(sample, detail_floor))
        if sample.observed_at < since:
            continue
        setup = settings.at(sample.source_id, sample.observed_at)
        rows[replace(link, settings=setup.settings), setup].append((sample, repeated))
    return {key: _group(key, found) for key, found in rows.items()}


def _reaches(sample: LinkSample, earlier: datetime) -> bool:
    """Say whether a report can repeat a value that the reporter cached at an earlier time."""
    return sample.observed_at - earlier <= cache_horizon(sample.report_interval_seconds)


def unsettled_links(
    samples: Iterable[LinkSample], since: datetime, known_since: datetime
) -> frozenset[tuple[str, str, str]]:
    """Find the neighbor links whose first report from `since` on needs an earlier history.

    A changed value or a pause that outlasts the cache starts a new count, so nothing before it
    matters. Until such a point is known, a report before `known_since` could still decide.
    """
    last: dict[tuple[str, str, str, str], LinkSample] = {}
    settled: set[tuple[str, str, str, str]] = set()
    for sample in sorted(samples, key=lambda sample: sample.observed_at):
        if sample.evidence != REPORTED_NEIGHBOR or sample.snr_db is None:
            continue
        link = (sample.transmitter, sample.receiver, sample.reporter, sample.source_id)
        previous = last.get(link)
        if previous is not None and previous.observed_at >= since:
            continue
        if (
            not _reaches(sample, known_since)
            if previous is None
            else previous.snr_db != sample.snr_db or not _reaches(sample, previous.observed_at)
        ):
            settled.add(link)
        last[link] = sample
    needed = {link for link, sample in last.items() if sample.observed_at >= since}
    return frozenset(link[:3] for link in needed - settled)


def numbered(
    *periods: Mapping[GroupKey, SignalGroup],
) -> tuple[dict[GroupKey, SignalGroup], ...]:
    """Number the groups of each link that had several radios or settings, oldest first.

    Without a number, two groups with equal values would look like one. The radio and the key
    of its settings stay out of every result.
    """
    begun: dict[Subject, dict[RadioSetup, datetime]] = defaultdict(dict)
    for groups in periods:
        for (subject, setup), group in groups.items():
            seen = begun[replace(subject, settings=None)]
            seen[setup] = min(seen.get(setup, group.first_at), group.first_at)
    numbers = {
        (link, setup): number
        for link, seen in begun.items()
        if len(seen) > 1
        for number, setup in enumerate(sorted(seen, key=seen.__getitem__), 1)
    }
    return tuple(
        {
            (subject, setup): replace(
                group,
                subject=replace(
                    subject, setup=numbers.get((replace(subject, settings=None), setup))
                ),
            )
            for (subject, setup), group in groups.items()
        }
        for groups in periods
    )


def _group(key: GroupKey, rows: Sequence[tuple[LinkSample, bool]]) -> SignalGroup:
    fresh = [row for row, repeated in rows if not repeated]
    return SignalGroup(
        *key,
        len(fresh),
        tuple((row.observed_at, row.snr_db) for row in fresh if row.snr_db is not None),
        len(rows) - len(fresh),
        rows[0][0].observed_at,
        rows[-1][0].observed_at,
    )


def middle_half(values: Sequence[float]) -> tuple[float, float] | None:
    if len(values) < MIN_SIGNAL_SAMPLES:
        return None
    low, _, high = quantiles(values, n=4, method="inclusive")
    return round(low, 2), round(high, 2)


def median_fact(group: SignalGroup, window: TimeRange) -> Fact | None:
    """Summarize known values. A group without one has no median, which is not zero."""
    if not group.known:
        return None
    return fact(
        Metric.SNR_MEDIAN,
        round(median(group.values), 2),
        window,
        group.subject,
        samples=len(group.known),
        spread=middle_half(group.values),
        derivation=MEDIAN_RULE,
    )


def median_series(group: SignalGroup, window: TimeRange) -> Series:
    """Show the median of each period. An empty period keeps its place without a value."""
    values: dict[datetime, list[float]] = defaultdict(list)
    for at, value in group.known:
        values[at].append(value)
    points = bucket_points(window, values, lambda listed: round(median(listed), 2))
    return series(Metric.SNR_MEDIAN, points, group.subject, derivation=MEDIAN_RULE)


@dataclass(frozen=True)
class SignalComparison:
    facts: tuple[Fact, ...]
    exclusions: tuple[Exclusion, ...]
    # How many links changed or stayed, before any output limit.
    compared: int


def compare_signal(
    before: Mapping[GroupKey, SignalGroup],
    after: Mapping[GroupKey, SignalGroup],
    baseline: TimeRange,
    window: TimeRange,
    *,
    limit: int,
) -> SignalComparison:
    """Compare each link with itself. The largest changes come first."""
    changes: list[tuple[Fact, Fact, Fact]] = []
    exclusions: list[Exclusion] = []
    setups_before = _setups_by_link(before)
    setups_after = _setups_by_link(after)
    for link in sorted(setups_before.keys() | setups_after.keys(), key=_link_order):
        used_before = setups_before.get(link, set())
        used_after = setups_after.get(link, set())
        if not used_before or not used_after:
            exclusions.append(Exclusion(ExclusionReason.ONLY_ONE_PERIOD, link, Metric.SNR_CHANGE))
            continue
        # One link with two radios or settings in either period is not one series.
        reason = incomparable(used_before | used_after)
        if reason is not None:
            exclusions.append(Exclusion(reason, link, Metric.SNR_CHANGE))
        for setup in sorted(used_before & used_after, key=str):
            if setup != UNRECORDED and setup.key is None:
                continue
            subject = replace(link, settings=setup.settings)
            first, second = before[subject, setup], after[subject, setup]
            if min(len(first.known), len(second.known)) < MIN_SIGNAL_SAMPLES:
                exclusions.append(
                    Exclusion(ExclusionReason.TOO_FEW_SAMPLES, second.subject, Metric.SNR_CHANGE)
                )
                continue
            changes.append(_change(first, second, baseline, window))
    changes.sort(key=lambda entry: (-abs(entry[2].value), entry[2].id))
    return SignalComparison(
        tuple(item for entry in changes[:limit] for item in entry), tuple(exclusions), len(changes)
    )


def _change(
    first: SignalGroup, second: SignalGroup, baseline: TimeRange, window: TimeRange
) -> tuple[Fact, Fact, Fact]:
    earlier, later = median_fact(first, baseline), median_fact(second, window)
    assert earlier is not None and later is not None
    difference = fact(
        Metric.SNR_CHANGE,
        round(later.value - earlier.value, 2),
        TimeRange(baseline.since, window.until),
        second.subject,
        samples=earlier.sample_count + later.sample_count,
        derivation=CHANGE_RULE,
        parents=(earlier, later),
    )
    return earlier, later, difference


def _setups_by_link(groups: Iterable[GroupKey]) -> dict[Subject, set[RadioSetup]]:
    found: dict[Subject, set[RadioSetup]] = defaultdict(set)
    for subject, setup in groups:
        found[replace(subject, settings=None)].add(setup)
    return found


def _link_order(subject: Subject) -> tuple[str, ...]:
    return tuple(
        value or ""
        for value in (
            subject.transmitter,
            subject.receiver,
            subject.reporter,
            subject.source_id,
            subject.evidence,
        )
    )
