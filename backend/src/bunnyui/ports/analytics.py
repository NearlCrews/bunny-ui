"""The bounded reads behind the mesh calculations. One reader sees one database snapshot."""

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from bunnyui.domain.analysis import NamedItem
from bunnyui.domain.analysis_activity import Attempt, HourlyActivity, SourceActivity
from bunnyui.domain.analysis_changes import Presence, Reconfiguration
from bunnyui.domain.analysis_power import Level
from bunnyui.domain.analysis_signal import LinkSample, SettingsRecord
from bunnyui.domain.weather import Batch, WeatherSite, Whereabouts
from bunnyui.domain.workspace import (
    Coverage,
    PositionRecord,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)


@dataclass(frozen=True)
class Moment:
    """The state that every read of one calculation shares."""

    cursor: str
    # The present, or the fixed reference time of an authored replay.
    clock: datetime
    fixture_mode: bool
    # Detail before this time has retired.
    detail_floor: datetime | None


@dataclass(frozen=True)
class Totals:
    # Senders that were heard, and their packets. A copy that does not say when its sender was
    # active counts as a packet, but not here.
    nodes_heard: int
    heard_packets: int
    packets: int
    receptions: int
    excluded: int
    link_directions: int


@dataclass(frozen=True)
class SourceHistory:
    sources: tuple[NamedItem, ...]
    intervals: tuple[Coverage, ...]
    # Losses that began in the window, by source.
    dropped: Mapping[str, int]


class AnalyticsReader(Protocol):
    @property
    def moment(self) -> Moment: ...

    def validate(self, filters: WorkspaceFilters, *nodes: str) -> None: ...

    def totals(self, query: WorkspaceQuery) -> Totals: ...

    def sources(self, query: WorkspaceQuery) -> SourceHistory: ...

    def activity(
        self, query: WorkspaceQuery, collecting: Mapping[str, Sequence[TimeRange]]
    ) -> tuple[SourceActivity, ...]: ...

    def senders(self, query: WorkspaceQuery) -> tuple[Presence, ...]: ...

    def nodes_heard(self, query: WorkspaceQuery) -> tuple[Presence, ...]: ...

    def hourly(
        self, query: WorkspaceQuery, sources: Collection[str], hours: Sequence[datetime]
    ) -> tuple[HourlyActivity, ...]: ...

    def link_samples(
        self, query: WorkspaceQuery, direction: tuple[str, str] | None = None
    ) -> tuple[LinkSample, ...]:
        """Read the samples of a window, after the neighbor reports that a cache can repeat."""
        ...

    def settings(
        self, sources: Collection[str], window: TimeRange
    ) -> tuple[SettingsRecord, ...]: ...

    def reconfigurations(
        self, sources: Collection[str], window: TimeRange
    ) -> tuple[Reconfiguration, ...]: ...

    def attempts(self, query: WorkspaceQuery) -> tuple[Attempt, ...]: ...

    def positions(self, query: WorkspaceQuery, at: datetime) -> Mapping[str, PositionRecord]: ...

    def node_places(
        self, nodes: Collection[str], window: TimeRange
    ) -> Mapping[str, tuple[Whereabouts, ...]]: ...

    def battery_levels(self, query: WorkspaceQuery, node: str) -> tuple[Level, ...]: ...

    def weather_sites(self, cutoff: datetime) -> tuple[WeatherSite, ...]: ...

    def weather(
        self, sites: Collection[str], window: TimeRange, cutoff: datetime
    ) -> Mapping[str, tuple[Batch, ...]]: ...

    def node_names(self, ids: Collection[str]) -> tuple[NamedItem, ...]: ...


class AnalyticsRepository(Protocol):
    def snapshot(self) -> AbstractContextManager[AnalyticsReader]: ...
