"""The read-only questions about the mesh, answered with calculated facts.

Each answer comes from one database snapshot, so its parts agree with each other. Nothing
here asks a model, sends a packet, or changes stored data.
"""

from collections.abc import Collection, Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from bunnyui.domain.analysis import (
    MAX_EVENTS,
    MAX_EXCLUSIONS,
    MAX_FACTS,
    MAX_SERIES,
    METHOD_VERSION,
    AnalysisError,
    AnalysisResult,
    AnalysisScope,
    ChangeEvent,
    ChangeKind,
    ComparisonRequest,
    Exclusion,
    Fact,
    Limitation,
    LinkRequest,
    Metric,
    NamedItem,
    PatternRequest,
    Series,
    SourceCoverage,
    Subject,
    Tool,
    fact,
    pin_window,
    require_window,
)
from bunnyui.domain.analysis_activity import (
    SourceActivity,
    activity_pattern,
    compare_rates,
    local_hours,
    rate_fact,
    reply_facts,
    usable_hours,
    usual_sources,
)
from bunnyui.domain.analysis_changes import (
    gap_events,
    link_presence,
    loss_events,
    move_events,
    presence_events,
    reconfiguration_events,
    settings_events,
)
from bunnyui.domain.analysis_coverage import (
    COVERAGE_TOLERANCE,
    collecting_share,
    collecting_times,
    measure,
)
from bunnyui.domain.analysis_coverage import limitations as coverage_limitations
from bunnyui.domain.analysis_power import battery
from bunnyui.domain.analysis_signal import (
    GroupKey,
    SettingsTimeline,
    SignalGroup,
    compare_signal,
    group_samples,
    median_fact,
    median_series,
    numbered,
)
from bunnyui.domain.auth import AuthError, Permission, Principal
from bunnyui.domain.weather import WeatherRequest, WeatherSite
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters, WorkspaceQuery
from bunnyui.ports.analytics import (
    AnalyticsReader,
    AnalyticsRepository,
    SourceHistory,
    Totals,
)
from bunnyui.services.weather_context import WeatherContext

DAY = timedelta(days=1)
LINK_DAYS, PATTERN_DAYS = 7 * DAY, 28 * DAY
# A source can deliver a record this much later than it was heard.
LATE_RECORDS = timedelta(minutes=15)
# Per result. The lists start with the most relevant entries.
SOURCE_LIMIT, SENDER_LIMIT, REPLY_LIMIT = 20, 20, 20
SIGNAL_LIMIT, UNUSUAL_LIMIT = 40, 20
# Beside weather, a link shows its strongest groups.
WEATHER_SIGNAL_LIMIT = 8
PACKET_RULE = "Distinct packets with at least one counted reception in the window."
RECEPTION_RULE = "Counted receptions. One packet can have several."
EXCLUDED_RULE = (
    "Observations that are not new receptions, such as retained, cached, or replayed copies."
)
SENDER_RULE = (
    "Distinct senders of the counted packets. A copy that does not show when its sender was "
    "active counts as a packet, but not here."
)
DIRECTION_RULE = "Distinct pairs of transmitter and receiver with evidence in the window."
SHARE_RULE = "Seconds in which the source collected, divided by the seconds of the window."
SAMPLES_RULE = (
    "Distinct observations of this link in this direction. "
    "A neighbor report that can repeat a cached value does not count again."
)
# Changes of the collection explain other changes, so they are never cut first.
_FIRST = (
    ChangeKind.SETTINGS_CHANGED,
    ChangeKind.RADIO_REPLACED,
    ChangeKind.SOURCE_RECONFIGURED,
    ChangeKind.OBSERVATIONS_LOST,
    ChangeKind.COLLECTION_STOPPED,
    ChangeKind.NODE_MOVED,
)


@dataclass(frozen=True)
class _Period:
    """One window of a calculation with its sources and how long they collected."""

    query: WorkspaceQuery
    history: SourceHistory
    coverage: tuple[SourceCoverage, ...]
    # The present of the calculation. Nothing here is known from after it.
    cutoff: datetime

    @property
    def reaches_present(self) -> bool:
        """Say whether records of this period can still arrive."""
        return self.window.until >= self.cutoff - LATE_RECORDS

    @property
    def window(self) -> TimeRange:
        return self.query.range

    @property
    def source_ids(self) -> list[str]:
        return [row.source_id for row in self.coverage]

    @property
    def by_source(self) -> dict[str, SourceCoverage]:
        return {row.source_id: row for row in self.coverage}


@dataclass(frozen=True)
class Pinned:
    window: TimeRange
    cutoff: datetime


class AnalyticsService:
    def __init__(self, repository: AnalyticsRepository) -> None:
        self._repository = repository

    @staticmethod
    def _require(principal: Principal) -> None:
        for permission in (Permission.ANALYSIS, Permission.OBSERVE):
            if permission not in principal.permissions:
                raise AuthError("permission_denied", 403)

    def moment(self, principal: Principal, scope: AnalysisScope) -> Pinned:
        """Fix the cutoff and the window of a question, and check its filters."""
        with self._open(principal, scope.filters) as reader:
            moment = reader.moment
            return Pinned(
                pin_window(scope.window, moment.clock, DAY, moment.detail_floor), moment.clock
            )

    def snapshot(self, principal: Principal, scope: AnalysisScope) -> AnalysisResult:
        """Summarize what was observed, by which sources, and how long they collected."""
        with self._open(principal, scope.filters) as reader:
            period = _period(reader, scope, DAY)
            senders = reader.senders(period.query)
            activity = _activity(reader, period)
            sources = sorted(
                period.coverage,
                key=lambda row: (
                    -(activity[row.source_id].receptions if row.source_id in activity else 0),
                    row.source_id,
                ),
            )
            replies = reply_facts(reader.attempts(period.query), period.window)
            facts = _totals(reader.totals(period.query), period)
            for row in sources[:SOURCE_LIMIT]:
                facts.extend(_share(row, period.window))
                if row.source_id in activity:
                    rate = rate_fact(activity[row.source_id], row, period.window)
                    facts.extend([rate] if rate is not None else [])
            facts.extend(
                fact(
                    Metric.LOGICAL_PACKETS,
                    float(row.samples),
                    period.window,
                    row.subject,
                    samples=row.samples,
                    derivation=PACKET_RULE,
                )
                for row in senders[:SENDER_LIMIT]
            )
            facts.extend(replies[:REPLY_LIMIT])
            return _result(
                reader,
                Tool.SNAPSHOT,
                period,
                facts=facts,
                limitations=(Limitation.OBSERVED_ONLY,),
                truncated=len(sources) > SOURCE_LIMIT
                or len(senders) > SENDER_LIMIT
                or len(replies) > REPLY_LIMIT,
            )

    def link(self, principal: Principal, request: LinkRequest) -> AnalysisResult:
        """Show the signal history of one link. Each direction and receiver stays separate."""
        with self._open(
            principal, request.scope.filters, request.transmitter, request.receiver
        ) as reader:
            period = _period(reader, request.scope, LINK_DAYS)
            directions = [(request.transmitter, request.receiver)]
            if request.both_directions:
                directions.append((request.receiver, request.transmitter))
            signal = _signal(reader, period, directions, MAX_SERIES)
            return _result(
                reader,
                Tool.LINK_HISTORY,
                period,
                facts=signal.facts,
                series=signal.series,
                events=signal.events,
                limitations=signal.limitations,
                truncated=signal.truncated,
            )

    def weather(self, principal: Principal, request: WeatherRequest) -> AnalysisResult:
        """Show weather beside the signal and the battery level of the same time.

        A value that changes together with the weather is not caused by it, so no calculation
        here joins the two.
        """
        with self._open(principal, request.scope.filters, *request.nodes) as reader:
            period = _period(reader, request.scope, LINK_DAYS)
            shown = WeatherContext(
                reader, period.window, period.cutoff, present=period.reaches_present
            )
            sites = reader.weather_sites(period.cutoff)
            if request.site is not None:
                sites = tuple(site for site in sites if site.id == request.site)
                if not sites:
                    raise AnalysisError("weather_site_not_found", 404)
            signal = _Signal()
            if request.transmitter is not None and request.receiver is not None:
                ends = (request.transmitter, request.receiver)
                signal = _signal(
                    reader,
                    period,
                    [ends, (request.receiver, request.transmitter)],
                    WEATHER_SIGNAL_LIMIT,
                )
            if request.nodes:
                shown.follow(request.nodes, sites)
            else:
                shown.stay_at(sites)
            shown.calculate(detailed=bool(request.nodes) or request.site is not None)
            powered = [
                found
                for node in request.nodes
                if (
                    found := battery(
                        node,
                        reader.battery_levels(period.query, node),
                        period.window,
                        period.query.filters.source,
                    )
                )
            ]
            facts = [*signal.facts, *(level for level, _ in powered), *shown.facts]
            series = [*signal.series, *(level for _, level in powered), *shown.series]
            return _result(
                reader,
                Tool.WEATHER,
                period,
                facts=facts,
                series=series[:MAX_SERIES],
                events=signal.events,
                limitations=(*signal.limitations, *shown.limitations),
                truncated=signal.truncated or shown.truncated or len(series) > MAX_SERIES,
                sites=sites,
                attributions=shown.attributions,
            )

    def compare(self, principal: Principal, request: ComparisonRequest) -> AnalysisResult:
        """Compare two periods, each link and each source only with itself."""
        with self._open(principal, request.scope.filters) as reader:
            after = _period(reader, request.scope, DAY)
            before = _baseline(reader, after, request.baseline)
            settings = _settings(reader, after, before)
            earlier, later = _activity(reader, before), _activity(reader, after)
            counts = {
                id: sum(rows[id].receptions for rows in (earlier, later) if id in rows)
                for id in {*before.source_ids, *after.source_ids}
            }
            sources = sorted(counts, key=lambda id: (-counts[id], id))
            shown = set(sources[:SOURCE_LIMIT])
            rates = compare_rates(
                earlier,
                later,
                [row for row in before.coverage if row.source_id in shown],
                [row for row in after.coverage if row.source_id in shown],
                settings,
                before.window,
                after.window,
            )
            groups_before, groups_after = numbered(
                _groups(reader, before, settings), _groups(reader, after, settings)
            )
            signal = compare_signal(
                groups_before, groups_after, before.window, after.window, limit=SIGNAL_LIMIT
            )
            facts = [
                *_totals(reader.totals(before.query), before),
                *_totals(reader.totals(after.query), after),
                *rates.facts,
                *signal.facts,
            ]
            limits = [Limitation.OBSERVED_ONLY, Limitation.NOT_LOSS, Limitation.SNR_CONDITIONAL]
            limits.append(Limitation.SAMPLES_DEPENDENT)
            limits.extend(rates.limitations)
            limits.extend(_unrecorded((*groups_before.values(), *groups_after.values())))
            limits.extend(_coverage_difference(before, after))
            return _result(
                reader,
                Tool.COMPARE,
                after,
                baseline=before,
                facts=facts,
                exclusions=(*rates.exclusions, *signal.exclusions),
                limitations=limits,
                truncated=len(sources) > SOURCE_LIMIT or signal.compared > SIGNAL_LIMIT,
            )

    def changes(self, principal: Principal, scope: AnalysisScope) -> AnalysisResult:
        """List what changed in a window, measured against the equal period before it."""
        with self._open(principal, scope.filters) as reader:
            after = _period(reader, scope, DAY)
            before = _baseline(reader, after, None)
            settings = _settings(reader, after, before)
            earlier, later = before.by_source, after.by_source
            events = [
                *settings_events(settings, after.window),
                *reconfiguration_events(reader.reconfigurations(after.source_ids, after.window)),
                *loss_events(after.coverage, after.window),
                *gap_events(after.history.intervals),
                *move_events(
                    reader.positions(after.query, after.window.since),
                    reader.positions(after.query, after.window.until),
                    after.window,
                ),
                *presence_events(
                    reader.nodes_heard(before.query),
                    reader.nodes_heard(after.query),
                    ChangeKind.NODE_APPEARED,
                    ChangeKind.NODE_NOT_HEARD,
                    earlier,
                    later,
                ),
                *presence_events(
                    link_presence(_groups(reader, before, settings).values()),
                    link_presence(_groups(reader, after, settings).values()),
                    ChangeKind.LINK_APPEARED,
                    ChangeKind.LINK_NOT_SEEN,
                    earlier,
                    later,
                ),
            ]
            limits = [Limitation.OBSERVED_ONLY, Limitation.NOT_LOSS]
            limits.extend(_settings_gap(settings, after))
            limits.extend(_coverage_difference(before, after))
            return _result(
                reader,
                Tool.CHANGES,
                after,
                baseline=before,
                events=events,
                limitations=limits,
            )

    def patterns(self, principal: Principal, request: PatternRequest) -> AnalysisResult:
        """Show the usual activity for each hour of a day or week, and unusual hours."""
        with self._open(principal, request.scope.filters) as reader:
            period = _period(reader, request.scope, PATTERN_DAYS)
            usual = usual_sources(period.history.intervals, period.window, period.source_ids)
            hours = local_hours(period.window, request.time_zone)
            found = activity_pattern(
                reader.hourly(period.query, usual, hours),
                usable_hours(period.history.intervals, hours, usual),
                period.window,
                request.cycle,
                request.time_zone,
                Subject(
                    network_id=request.scope.filters.network, source_id=request.scope.filters.source
                ),
                limit=UNUSUAL_LIMIT,
            )
            return _result(
                reader,
                Tool.PATTERNS,
                period,
                facts=found.facts,
                series=found.series,
                limitations=found.limitations,
                truncated=found.truncated,
            )

    @contextmanager
    def _open(
        self, principal: Principal, filters: WorkspaceFilters, *nodes: str
    ) -> Generator[AnalyticsReader]:
        self._require(principal)
        with self._repository.snapshot() as reader:
            reader.validate(filters, *nodes)
            yield reader


@dataclass(frozen=True)
class _Signal:
    """The signal history of one link, with the settings changes of its sources."""

    facts: tuple[Fact, ...] = ()
    series: tuple[Series, ...] = ()
    events: tuple[ChangeEvent, ...] = ()
    limitations: tuple[Limitation, ...] = ()
    truncated: bool = False


def _signal(
    reader: AnalyticsReader, period: _Period, directions: Iterable[tuple[str, str]], limit: int
) -> _Signal:
    settings = _settings(reader, period)
    groups: list[SignalGroup] = []
    for direction in directions:
        (found,) = numbered(_groups(reader, period, settings, direction))
        groups.extend(
            sorted(found.values(), key=lambda group: (-group.samples, str(group.subject)))
        )
    facts: list[Fact] = []
    series: list[Series] = []
    for group in groups[:limit]:
        facts.append(
            fact(
                Metric.LINK_SAMPLES,
                float(group.samples),
                period.window,
                group.subject,
                samples=group.samples,
                derivation=SAMPLES_RULE,
            )
        )
        summary = median_fact(group, period.window)
        if summary is not None:
            facts.append(summary)
            series.append(median_series(group, period.window))
    reporting = {group.subject.source_id for group in groups}
    return _Signal(
        tuple(facts),
        tuple(series),
        tuple(
            event
            for event in settings_events(settings, period.window)
            if event.subject.source_id in reporting
        ),
        (
            Limitation.OBSERVED_ONLY,
            Limitation.SNR_CONDITIONAL,
            Limitation.SAMPLES_DEPENDENT,
            *_unrecorded(groups),
        ),
        len(groups) > limit,
    )


def _clock(reader: AnalyticsReader, scope: AnalysisScope) -> datetime:
    clock = reader.moment.clock
    return clock if scope.cutoff is None else min(clock, scope.cutoff)


def _period(reader: AnalyticsReader, scope: AnalysisScope, default: timedelta) -> _Period:
    cutoff = _clock(reader, scope)
    window = pin_window(scope.window, cutoff, default, reader.moment.detail_floor)
    return _read_period(reader, WorkspaceQuery(scope.filters, window), cutoff)


def _baseline(reader: AnalyticsReader, after: _Period, baseline: TimeRange | None) -> _Period:
    window = after.window
    period = baseline or TimeRange(window.since - (window.until - window.since), window.since)
    require_window(period)
    return _read_period(reader, WorkspaceQuery(after.query.filters, period), after.cutoff)


def _read_period(reader: AnalyticsReader, query: WorkspaceQuery, cutoff: datetime) -> _Period:
    history = reader.sources(query)
    ids = [item.id for item in history.sources]
    return _Period(
        query, history, measure(history.intervals, query.range, ids, history.dropped), cutoff
    )


def _settings(
    reader: AnalyticsReader, period: _Period, baseline: _Period | None = None
) -> SettingsTimeline:
    since = period.window.since if baseline is None else baseline.window.since
    ids = {*period.source_ids, *(baseline.source_ids if baseline is not None else ())}
    return SettingsTimeline(reader.settings(ids, TimeRange(since, period.window.until)))


def _activity(reader: AnalyticsReader, period: _Period) -> dict[str, SourceActivity]:
    times = collecting_times(period.history.intervals, period.window, period.source_ids)
    return {row.source_id: row for row in reader.activity(period.query, times)}


def _groups(
    reader: AnalyticsReader,
    period: _Period,
    settings: SettingsTimeline,
    direction: tuple[str, str] | None = None,
) -> dict[GroupKey, SignalGroup]:
    samples = reader.link_samples(period.query, direction)
    return group_samples(samples, settings, period.window.since, reader.moment.detail_floor)


def _totals(totals: Totals, period: _Period) -> list[Fact]:
    filters = period.query.filters
    subject = Subject(network_id=filters.network, source_id=filters.source, node_id=filters.node)
    return [
        fact(metric, float(value), period.window, subject, samples=samples, derivation=rule)
        for metric, value, samples, rule in (
            (Metric.NODES_HEARD, totals.nodes_heard, totals.heard_packets, SENDER_RULE),
            (Metric.LOGICAL_PACKETS, totals.packets, totals.receptions, PACKET_RULE),
            (Metric.RECEPTIONS, totals.receptions, totals.receptions, RECEPTION_RULE),
            (Metric.EXCLUDED_OBSERVATIONS, totals.excluded, totals.excluded, EXCLUDED_RULE),
            (
                Metric.LINK_DIRECTIONS,
                totals.link_directions,
                totals.link_directions,
                DIRECTION_RULE,
            ),
        )
    ]


def _share(row: SourceCoverage, window: TimeRange) -> tuple[Fact, ...]:
    """Give the known share of a source. A source without any known collection has no zero."""
    if not row.total_seconds or (row.unknown_seconds and not row.collecting_seconds):
        return ()
    return (
        fact(
            Metric.COLLECTION_SHARE,
            round(collecting_share(row), 4),
            window,
            Subject(source_id=row.source_id),
            samples=row.collecting_seconds,
            denominator=row.total_seconds,
            derivation=SHARE_RULE,
        ),
    )


def _unrecorded(groups: Iterable[SignalGroup]) -> tuple[Limitation, ...]:
    unknown = any(group.setup.key is None for group in groups)
    return (Limitation.SETTINGS_UNRECORDED,) if unknown else ()


def _settings_gap(settings: SettingsTimeline, period: _Period) -> tuple[Limitation, ...]:
    unknown = any(
        setup.key is None
        for source in period.source_ids
        for setup in settings.throughout(source, period.window)
    )
    return (Limitation.SETTINGS_UNRECORDED,) if unknown else ()


def _coverage_difference(before: _Period, after: _Period) -> tuple[Limitation, ...]:
    earlier, later = before.by_source, after.by_source
    differs = any(
        abs(collecting_share(earlier[id]) - collecting_share(later[id])) > COVERAGE_TOLERANCE
        for id in earlier.keys() & later.keys()
    )
    return (Limitation.COVERAGE_DIFFERS,) if differs or earlier.keys() != later.keys() else ()


def _result(
    reader: AnalyticsReader,
    tool: Tool,
    period: _Period,
    *,
    baseline: _Period | None = None,
    facts: Sequence[Fact] = (),
    series: Sequence[Series] = (),
    events: Sequence[ChangeEvent] = (),
    exclusions: Sequence[Exclusion] = (),
    limitations: Iterable[Limitation] = (),
    truncated: bool = False,
    sites: Sequence[WeatherSite] = (),
    attributions: tuple[str, ...] = (),
) -> AnalysisResult:
    """Bound the lists, name everything they refer to, and state each limit once."""
    moment = reader.moment
    truncated = (
        truncated
        or len(facts) > MAX_FACTS
        or len(events) > MAX_EVENTS
        or len(exclusions) > MAX_EXCLUSIONS
    )
    limits = [*limitations]
    for part in (period, baseline):
        limits.extend(coverage_limitations(part.coverage) if part is not None else ())
    if period.reaches_present:
        limits.append(Limitation.PERIOD_NOT_FINISHED)
    if truncated:
        limits.append(Limitation.OUTPUT_TRUNCATED)
    facts, exclusions = _unique(facts)[:MAX_FACTS], exclusions[:MAX_EXCLUSIONS]
    events = _shown_events(events)
    subjects = [item.subject for item in (*facts, *series, *events, *exclusions)]
    sources = {
        item.id: item for part in (period, baseline) if part for item in part.history.sources
    }
    return AnalysisResult(
        tool=tool,
        method_version=METHOD_VERSION,
        cursor=moment.cursor,
        cutoff=period.cutoff,
        fixture_mode=moment.fixture_mode,
        window=period.window,
        baseline=baseline.window if baseline is not None else None,
        filters=period.query.filters,
        facts=tuple(facts),
        series=tuple(_unique(series)),
        events=tuple(events),
        coverage=period.coverage,
        baseline_coverage=baseline.coverage if baseline is not None else (),
        exclusions=tuple(exclusions),
        limitations=tuple(dict.fromkeys(limits)),
        truncated=truncated,
        nodes=_names(reader, {id for subject in subjects for id in subject.node_ids}),
        sources=tuple(sources[id] for id in sorted(sources)),
        sites=tuple(NamedItem(site.id, site.name) for site in sites),
        attributions=attributions,
    )


def _names(reader: AnalyticsReader, ids: Collection[str]) -> tuple[NamedItem, ...]:
    return reader.node_names(ids) if ids else ()


def _unique[Item: (Fact, Series)](items: Iterable[Item]) -> list[Item]:
    """Keep one of two equal items, such as a total that a selector limits to one sender."""
    return list({item.id: item for item in items}.values())


def _shown_events(events: Iterable[ChangeEvent]) -> list[ChangeEvent]:
    """Keep the changes of the collection, then the strongest others, in time order."""
    ranked = sorted(
        events,
        key=lambda event: (
            _FIRST.index(event.kind) if event.kind in _FIRST else len(_FIRST),
            -(event.amount or 0),
            event.at,
            event.id,
        ),
    )
    return sorted(ranked[:MAX_EVENTS], key=lambda event: (event.at, event.id))
