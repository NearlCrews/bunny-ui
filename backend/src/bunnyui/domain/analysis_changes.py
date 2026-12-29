"""Events between two equal periods: what appeared, what stopped, and what was changed.

An event states what the sources observed. A link or a node that is not seen any more can
still exist, so its event is not evidence of an outage.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import asin, cos, radians, sin, sqrt
from typing import Protocol

from bunnyui.domain.analysis import (
    ChangeEvent,
    ChangeKind,
    SourceCoverage,
    Subject,
    Unit,
    change,
)
from bunnyui.domain.analysis_coverage import collecting_share
from bunnyui.domain.analysis_signal import SettingsTimeline, SignalGroup, settings_differ
from bunnyui.domain.positions import precision_cell
from bunnyui.domain.workspace import Coverage, PositionRecord, TimeRange

# A shorter interruption is normal for a reconnecting source.
MIN_GAP = timedelta(minutes=5)
# A link or node with fewer samples in the earlier period could be absent by chance.
MIN_EARLIER_SAMPLES = 5
# Without this much earlier collection, "new" only means "not collected before".
MIN_EARLIER_SHARE = 0.5
MIN_MOVE_KM = 0.5
EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class Presence:
    """How often one link or node was observed during a period, and when."""

    subject: Subject
    samples: int
    first_at: datetime
    last_at: datetime
    # Every source that observed it. Another source says nothing about its absence.
    sources: frozenset[str]


@dataclass(frozen=True)
class Reconfiguration:
    source_id: str
    at: datetime


def gap_events(intervals: Iterable[Coverage]) -> tuple[ChangeEvent, ...]:
    """Join touching gaps of a source, and list those that are long enough to matter."""
    merged: list[Coverage] = []
    for row in sorted(
        (row for row in intervals if row.state == "gap"),
        key=lambda row: (row.source_id, row.since, row.until),
    ):
        last = merged[-1] if merged else None
        if last is not None and last.source_id == row.source_id and row.since <= last.until:
            merged[-1] = Coverage(
                row.source_id, last.since, max(last.until, row.until), "gap", last.note
            )
        else:
            merged.append(row)
    return tuple(
        change(
            ChangeKind.COLLECTION_STOPPED,
            row.since,
            Subject(source_id=row.source_id),
            until=row.until,
            amount=round((row.until - row.since) / timedelta(hours=1), 2),
            unit=Unit.HOURS,
        )
        for row in merged
        if row.until - row.since >= MIN_GAP
    )


def loss_events(coverage: Iterable[SourceCoverage], window: TimeRange) -> tuple[ChangeEvent, ...]:
    return tuple(
        change(
            ChangeKind.OBSERVATIONS_LOST,
            window.since,
            Subject(source_id=row.source_id),
            until=window.until,
            amount=float(row.dropped),
            unit=Unit.COUNT,
        )
        for row in coverage
        if row.dropped
    )


def settings_events(settings: SettingsTimeline, window: TimeRange) -> tuple[ChangeEvent, ...]:
    """List changed settings and replaced radios. A radio's own ID stays out of the event.

    A record that only adds what was unknown is no change. Settings can change under the same
    name, and custom settings have none.
    """
    found: list[ChangeEvent] = []
    for before, after in settings.changes(window):
        subject = Subject(source_id=after.source_id)
        if None not in (before.radio, after.radio) and before.radio != after.radio:
            found.append(change(ChangeKind.RADIO_REPLACED, after.since, subject))
        if settings_differ(before.setup, after.setup):
            found.append(
                change(
                    ChangeKind.SETTINGS_CHANGED,
                    after.since,
                    subject,
                    before=before.settings or "other",
                    after=after.settings or "other",
                )
            )
    return tuple(found)


def reconfiguration_events(rows: Iterable[Reconfiguration]) -> tuple[ChangeEvent, ...]:
    return tuple(
        change(ChangeKind.SOURCE_RECONFIGURED, row.at, Subject(source_id=row.source_id))
        for row in rows
    )


def presence_events(
    before: Iterable[Presence],
    after: Iterable[Presence],
    appeared: ChangeKind,
    missing: ChangeKind,
    earlier_coverage: Mapping[str, SourceCoverage],
    later_coverage: Mapping[str, SourceCoverage],
) -> tuple[ChangeEvent, ...]:
    """Compare what two periods observed, only where the same sources collected in both.

    Something counts as gone only while every source that observed it still collected. It
    counts as new if at least one source that observed it had already collected before.
    """
    earlier = {row.subject: row for row in before}
    later = {row.subject: row for row in after}
    found = [
        change(
            appeared,
            later[subject].first_at,
            subject,
            amount=float(later[subject].samples),
            unit=Unit.COUNT,
        )
        for subject in later.keys() - earlier.keys()
        # A repeated value alone is no new observation.
        if later[subject].samples
        and any(_collected(id, earlier_coverage) for id in later[subject].sources)
    ]
    found.extend(
        change(
            missing,
            earlier[subject].last_at,
            subject,
            amount=float(earlier[subject].samples),
            unit=Unit.COUNT,
        )
        for subject in earlier.keys() - later.keys()
        if earlier[subject].samples >= MIN_EARLIER_SAMPLES
        and all(_collected(id, later_coverage) for id in earlier[subject].sources)
    )
    return tuple(found)


def link_presence(groups: Iterable[SignalGroup]) -> tuple[Presence, ...]:
    """Add up the groups of each link, whatever the radio and the settings were."""
    links: dict[Subject, list[SignalGroup]] = defaultdict(list)
    for group in groups:
        links[replace(group.subject, settings=None)].append(group)
    return tuple(
        Presence(
            link,
            sum(group.samples for group in found),
            min(group.first_at for group in found),
            max(group.last_at for group in found),
            frozenset({link.source_id} if link.source_id is not None else ()),
        )
        for link, found in links.items()
    )


def _collected(source_id: str, coverage: Mapping[str, SourceCoverage]) -> bool:
    row = coverage.get(source_id)
    return row is not None and collecting_share(row) >= MIN_EARLIER_SHARE


def move_events(
    before: Mapping[str, PositionRecord], after: Mapping[str, PositionRecord], window: TimeRange
) -> tuple[ChangeEvent, ...]:
    """List nodes whose reported position moved by more than its own uncertainty.

    Only the distance is named. An operator's position is a correction, not a movement.
    """
    found: list[ChangeEvent] = []
    for node in sorted(before.keys() & after.keys()):
        first, last = before[node], after[node]
        if "operator_override" in {first.origin, last.origin}:
            continue
        at = last.received_at or last.observed_at
        if not window.since <= at < window.until:
            continue
        distance = kilometers(first, last)
        if distance >= max(MIN_MOVE_KM, _uncertainty(first) + _uncertainty(last)):
            found.append(
                change(
                    ChangeKind.NODE_MOVED,
                    at,
                    Subject(node_id=node),
                    amount=round(distance, 1),
                    unit=Unit.KILOMETERS,
                )
            )
    return tuple(found)


class Coordinates(Protocol):
    @property
    def latitude(self) -> float: ...

    @property
    def longitude(self) -> float: ...


def kilometers(first: Coordinates, second: Coordinates) -> float:
    south, north = radians(first.latitude), radians(second.latitude)
    east = radians(second.longitude - first.longitude)
    half = sin((north - south) / 2) ** 2 + cos(south) * cos(north) * sin(east / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(min(1.0, sqrt(half)))


def _uncertainty(record: PositionRecord) -> float:
    """Return half the diagonal of a reduced cell, or the stated precision, in kilometers."""
    cell = precision_cell(record)
    if cell is not None:
        width = radians((cell.east_i - cell.west_i) / 1e7) * cos(radians(record.latitude))
        height = radians((cell.north_i - cell.south_i) / 1e7)
        return EARTH_RADIUS_KM * sqrt(width**2 + height**2) / 2
    return (record.precision_m or 0.0) / 1000
