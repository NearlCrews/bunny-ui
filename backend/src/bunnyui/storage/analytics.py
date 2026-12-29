"""Bounded reads for the mesh calculations, over the same selection as the workspace.

Every read of one calculation shares one repeatable-read snapshot. A total here therefore
equals the total that the workspace shows for the same selectors and the same time.
"""

import re
from collections.abc import Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta

from bunnyui.domain.analysis import NamedItem, Subject
from bunnyui.domain.analysis_activity import Attempt, HourlyActivity, SourceActivity
from bunnyui.domain.analysis_changes import Presence, Reconfiguration
from bunnyui.domain.analysis_power import Level
from bunnyui.domain.analysis_signal import LinkSample, SettingsRecord, unsettled_links
from bunnyui.domain.observations import Cursor, utc_now
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.weather import Batch, Spot, WeatherSite, Whereabouts
from bunnyui.domain.workspace import (
    MQTT_HOP,
    REFERENCE_TIME,
    DetailHistoryExpired,
    PositionRecord,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import REPORTED_NEIGHBOR
from bunnyui.ports.analytics import AnalyticsReader, Moment, SourceHistory, Totals
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState, LinkFact, TelemetryFact
from bunnyui.storage.ingest_tables import PositionCandidateRow
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.replay import ReplayPosition
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.source_tables import (
    PositionRemovalRow,
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceSettingsRow,
)
from bunnyui.storage.sql_workspace import among, code_point, stream, workspace_session
from bunnyui.storage.weather import read_batches, read_sites
from bunnyui.storage.workspace import read_sources
from bunnyui.storage.workspace_details import matching_ids, node_positions
from bunnyui.storage.workspace_selection import EvidenceSelection, select_evidence, validate_filters
from sqlalchemy import (
    ARRAY,
    ColumnElement,
    DateTime,
    Row,
    Select,
    and_,
    cast,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    union,
)
from sqlalchemy.dialects.postgresql import TSTZMULTIRANGE, Range, distinct_on
from sqlalchemy.orm import Session, aliased

# A larger result would describe too much to compare. The caller narrows the selection.
MAX_SAMPLES = 250_000
MAX_GROUPS = 20_000
# Every node that was ever heard counts, so a public feed can bring many thousands.
MAX_NODES = 50_000
MAX_ATTEMPTS = 20_000
MAX_SETTINGS = 5_000
MAX_POSITIONS = 100_000
# Each of these times needs its own read.
MAX_AUTHORED = 500
# The first step back before a window. It is longer than a default neighbor cache.
NEIGHBOR_LOOKBACK = timedelta(days=2)
_TIMES = ARRAY(DateTime(timezone=True))
_INSTANT = timedelta(microseconds=1)
_NATIVE = re.compile(r"![0-9a-f]{8}")


class PostgresAnalyticsRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    @contextmanager
    def snapshot(self) -> Generator[AnalyticsReader]:
        with workspace_session(self._database) as session:
            state = session.get(RuntimeState, 1)
            evidence = session.get(EvidenceState, 1)
            if state is None:
                raise RuntimeError("foundation state is missing")
            if evidence is None or evidence.version != EVIDENCE_VERSION or not evidence.ready:
                raise RuntimeError("workspace evidence is still being rebuilt")
            yield _Reader(
                session,
                Moment(
                    str(Cursor(state.epoch, state.sequence)),
                    REFERENCE_TIME if state.fixture_mode else utc_now(),
                    state.fixture_mode,
                    session.scalar(select(MaintenanceStateRow.detail_floor)),
                ),
            )


class _Reader:
    def __init__(self, session: Session, moment: Moment) -> None:
        self._session = session
        self._moment = moment
        self._selections: dict[WorkspaceQuery, EvidenceSelection] = {}

    @property
    def moment(self) -> Moment:
        return self._moment

    def validate(self, filters: WorkspaceFilters, *nodes: str) -> None:
        validate_filters(self._session, filters)
        for node in nodes:
            validate_filters(self._session, WorkspaceFilters(node=node))

    def totals(self, query: WorkspaceQuery) -> Totals:
        selection = self._select(query)
        rows, links = selection.receptions, selection.links
        counted = rows.c.counts_as_traffic
        heard = and_(counted, rows.c.updates_sender_last_heard)
        nodes, heard_packets, packets, receptions, excluded = self._session.execute(
            select(
                func.count(rows.c.sender.distinct()).filter(heard),
                func.count(rows.c.packet.distinct()).filter(heard),
                func.count(rows.c.packet.distinct()).filter(counted),
                func.count().filter(counted),
                func.count().filter(~counted),
            ).select_from(rows)
        ).one()
        directions = (
            select(links.c.transmitter, links.c.receiver)
            .where(links.c.evidence != MQTT_HOP)
            .distinct()
            .subquery("direction")
        )
        return Totals(
            nodes,
            heard_packets,
            packets,
            receptions,
            excluded,
            self._session.scalar(select(func.count()).select_from(directions)) or 0,
        )

    def sources(self, query: WorkspaceQuery) -> SourceHistory:
        """Read the sources of the selection, with their coverage and their losses.

        A loss belongs to the window in which it began, so that adjacent windows can be added.
        """
        found = read_sources(self._session, query, self._moment.fixture_mode, self._moment.clock)
        elsewhere = self._elsewhere(query)
        sources = [row for row in found.sources if row.id not in elsewhere]
        return SourceHistory(
            tuple(NamedItem(row.id, row.name) for row in sources),
            tuple(row for row in found.coverage if row.source_id not in elsewhere),
            {source: count for source, count in found.dropped.items() if source not in elsewhere},
        )

    def _elsewhere(self, query: WorkspaceQuery) -> set[str]:
        """Find the sources that are known to have served only other networks in the window."""
        network, window = query.filters.network, query.range
        if network is None:
            return set()
        following = (
            func.lead(SourceGenerationRow.started_at)
            .over(
                partition_by=SourceGenerationRow.source_id,
                order_by=SourceGenerationRow.generation,
            )
            .label("ended_at")
        )
        runs = select(
            SourceGenerationRow.source_id,
            SourceGenerationRow.network_id,
            SourceGenerationRow.started_at,
            following,
        ).subquery("source_run")
        served = select(runs.c.source_id, runs.c.network_id).where(
            runs.c.started_at < window.until,
            or_(runs.c.ended_at.is_(None), runs.c.ended_at > window.since),
        )
        networks: dict[str, set[str]] = {}
        for source, found in self._session.execute(served.distinct()):
            networks.setdefault(source, set()).add(found)
        # Only a source without a record of this time is placed by its present configuration.
        for source, found in self._session.execute(
            select(SourceConfigurationRow.id, SourceConfigurationRow.network_id)
        ):
            networks.setdefault(source, {found})
        others = {source for source, found in networks.items() if network not in found}
        rows = self._select(query).receptions
        seen = select(rows.c.source_id).where(among(rows.c.source_id, others)).distinct()
        return others - set(self._session.scalars(seen)) if others else others

    def activity(
        self, query: WorkspaceQuery, collecting: Mapping[str, Sequence[TimeRange]]
    ) -> tuple[SourceActivity, ...]:
        """Count the receptions of each source, and those from the times that it collected."""
        rows = self._select(query).receptions
        inside: list[ColumnElement[bool]] = [
            and_(
                rows.c.source_id == source,
                literal(
                    [Range(time.since, time.until) for time in times], TSTZMULTIRANGE()
                ).contains(rows.c.received_at),
            )
            for source, times in sorted(collecting.items())
            if times
        ]
        within = or_(false(), *inside)
        way = func.jsonb_build_array(rows.c.receiver, rows.c.evidence)
        statement = (
            select(
                rows.c.source_id,
                func.count(),
                func.count().filter(within),
                func.jsonb_agg(way.distinct()).filter(within),
            )
            .where(rows.c.counts_as_traffic)
            .group_by(rows.c.source_id)
            .order_by(code_point(rows.c.source_id))
        )
        return tuple(
            SourceActivity(
                source,
                receptions,
                collected,
                frozenset((receiver or "", evidence or "") for receiver, evidence in ways or ()),
            )
            for source, receptions, collected, ways in self._session.execute(statement)
        )

    def senders(self, query: WorkspaceQuery) -> tuple[Presence, ...]:
        """Count the packets of each sender. Several receptions of a packet count once."""
        return self._presence(query, heard=False)

    def nodes_heard(self, query: WorkspaceQuery) -> tuple[Presence, ...]:
        """List the senders that were active, by the rule that dates when a node was heard."""
        return self._presence(query, heard=True)

    def _presence(self, query: WorkspaceQuery, *, heard: bool) -> tuple[Presence, ...]:
        rows = self._select(query).receptions
        packets = func.count(rows.c.packet.distinct())
        statement = (
            select(
                rows.c.network_id,
                rows.c.sender,
                packets,
                func.min(rows.c.received_at),
                func.max(rows.c.received_at),
                func.array_agg(rows.c.source_id.distinct()),
            )
            .where(
                rows.c.counts_as_traffic,
                *([rows.c.updates_sender_last_heard] if heard else []),
            )
            .group_by(rows.c.network_id, rows.c.sender)
            .order_by(packets.desc(), code_point(rows.c.sender))
        )
        return tuple(
            Presence(Subject(network_id=network, node_id=node), count, first, last, frozenset(ids))
            for network, node, count, first, last, ids in self._bounded(statement, MAX_GROUPS)
        )

    def hourly(
        self, query: WorkspaceQuery, sources: Collection[str], hours: Sequence[datetime]
    ) -> tuple[HourlyActivity, ...]:
        """Count the packets of some sources by the hour of their first counted reception."""
        rows = self._select(query).receptions
        first = (
            select(func.min(rows.c.received_at).label("at"))
            .where(rows.c.counts_as_traffic, among(rows.c.source_id, sources))
            .group_by(rows.c.packet)
            .subquery("first_reception")
        )
        if not hours or not sources:
            return ()
        # Hours can be missing between two listed ones, so the end of each hour is an edge too.
        edges = sorted({edge for start in hours for edge in (start, start + timedelta(hours=1))})
        # The number of edges at or before a reception.
        place = func.width_bucket(first.c.at, literal(edges, _TIMES)).label("place")
        statement = select(place, func.count()).group_by(place)
        counts: dict[int, int] = {
            number: count for number, count in self._session.execute(statement) if number
        }
        listed = set(hours)
        return tuple(
            HourlyActivity(edges[number - 1], count)
            for number, count in sorted(counts.items())
            if edges[number - 1] in listed
        )

    def link_samples(
        self, query: WorkspaceQuery, direction: tuple[str, str] | None = None
    ) -> tuple[LinkSample, ...]:
        """Read the window, and as much before it as decides which neighbor reports count.

        Without a fixed start, the same report could count in one window and not in another.
        """
        found = self._samples(self._select(query), direction)
        since, step = query.range.since, NEIGHBOR_LOOKBACK
        first: datetime | None = None
        while links := unsettled_links(found, query.range.since, since):
            first = first or self._first_neighbor_report()
            if first is None or since <= first:
                break
            before = TimeRange(max(since - step, first), since)
            earlier = self._select(WorkspaceQuery(query.filters, before))
            found = (*self._samples(earlier, direction, links), *found)
            since, step = before.since, 2 * step
        return found

    def _first_neighbor_report(self) -> datetime | None:
        """Return the time of the first report that is stored and that a question can reach."""
        floor = self._moment.detail_floor
        return self._session.scalar(
            select(LinkFact.observed_at)
            .where(
                LinkFact.evidence == REPORTED_NEIGHBOR,
                *([LinkFact.observed_at >= floor] if floor is not None else []),
            )
            .order_by(LinkFact.observed_at)
            .limit(1)
        )

    def _samples(
        self,
        selection: EvidenceSelection,
        direction: tuple[str, str] | None,
        neighbors: Collection[tuple[str, str, str]] | None = None,
    ) -> tuple[LinkSample, ...]:
        """Read all samples, or only the reports of some neighbor links."""
        rows = selection.links
        statement = (
            select(
                rows.c.observed_at,
                NodeProjection.network_id,
                rows.c.transmitter,
                rows.c.receiver,
                rows.c.reporter,
                rows.c.source_id,
                rows.c.evidence,
                rows.c.snr_db,
                rows.c.report_interval_seconds,
            )
            .select_from(rows)
            .join(NodeProjection, NodeProjection.id == rows.c.transmitter)
            .where(rows.c.evidence != MQTT_HOP)
            .order_by(rows.c.observed_at, code_point(rows.c.id))
        )
        if direction is not None:
            statement = statement.where(
                rows.c.transmitter == direction[0], rows.c.receiver == direction[1]
            )
        if neighbors is not None:
            transmitters, receivers, reporters = zip(*neighbors, strict=True)
            statement = statement.where(
                rows.c.evidence == REPORTED_NEIGHBOR,
                among(rows.c.transmitter, set(transmitters)),
                among(rows.c.receiver, set(receivers)),
                among(rows.c.reporter, set(reporters)),
            )
        return tuple(LinkSample(*row) for row in self._bounded(statement, MAX_SAMPLES))

    def settings(self, sources: Collection[str], window: TimeRange) -> tuple[SettingsRecord, ...]:
        """Read the changes in a window, and the record before them."""
        earlier = aliased(SourceSettingsRow)
        begun = (
            select(func.max(earlier.since))
            .where(earlier.source_id == SourceSettingsRow.source_id, earlier.since < window.since)
            .scalar_subquery()
        )
        statement = (
            select(
                SourceSettingsRow.source_id,
                SourceSettingsRow.since,
                SourceSettingsRow.settings,
                SourceSettingsRow.radio_id,
                SourceSettingsRow.settings_key,
            )
            .where(
                among(SourceSettingsRow.source_id, sources),
                SourceSettingsRow.since < window.until,
                or_(SourceSettingsRow.since >= window.since, SourceSettingsRow.since == begun),
            )
            .order_by(SourceSettingsRow.source_id, SourceSettingsRow.since)
        )
        return tuple(SettingsRecord(*row) for row in self._bounded(statement, MAX_SETTINGS))

    def reconfigurations(
        self, sources: Collection[str], window: TimeRange
    ) -> tuple[Reconfiguration, ...]:
        """Find sessions that started with another revision. A reconnection is no change."""
        previous = (
            func.lag(SourceGenerationRow.revision)
            .over(
                partition_by=SourceGenerationRow.source_id,
                order_by=SourceGenerationRow.generation,
            )
            .label("previous")
        )
        runs = (
            select(
                SourceGenerationRow.source_id,
                SourceGenerationRow.started_at,
                SourceGenerationRow.revision,
                previous,
            )
            .where(among(SourceGenerationRow.source_id, sources))
            .subquery("source_run")
        )
        statement = (
            select(runs.c.source_id, runs.c.started_at)
            .where(
                runs.c.previous.is_not(None),
                runs.c.previous != runs.c.revision,
                runs.c.started_at >= window.since,
                runs.c.started_at < window.until,
            )
            .order_by(runs.c.started_at, runs.c.source_id)
        )
        return tuple(Reconfiguration(*row) for row in self._bounded(statement, MAX_SETTINGS))

    def attempts(self, query: WorkspaceQuery) -> tuple[Attempt, ...]:
        """List requests that a radio sent in the window, for targets that the query selects."""
        filters = query.filters
        statement = select(
            CommandRow.dispatched_at,
            CommandRow.source_id,
            CommandRow.network_id,
            CommandRow.target_id,
            CommandRow.operation,
            CommandRow.state,
        ).where(
            CommandRow.dispatched_at >= query.range.since,
            CommandRow.dispatched_at < query.range.until,
        )
        if filters.source is not None:
            statement = statement.where(CommandRow.source_id == filters.source)
        if filters.network is not None:
            statement = statement.where(CommandRow.network_id == filters.network)
        rows = [
            Attempt(at, source, network, mesh_node_id(network, int(target[1:], 16)), operation, end)
            for at, source, network, target, operation, end in self._bounded(
                statement.order_by(CommandRow.sequence), MAX_ATTEMPTS
            )
            if at is not None and _NATIVE.fullmatch(target)
        ]
        selection = self._select(query)
        selected = set(
            self._session.scalars(
                selection.nodes.where(among(NodeProjection.id, {row.node_id for row in rows}))
            )
        )
        return tuple(row for row in rows if row.node_id in selected)

    def positions(self, query: WorkspaceQuery, at: datetime) -> Mapping[str, PositionRecord]:
        """Read the effective position of each matching node just before one time."""
        selection = self._select(query)
        ids = matching_ids(self._session, selection, MAX_NODES + 1)
        if len(ids) > MAX_NODES:
            raise WorkspaceQueryTooLarge("analysis positions exceed the node budget")
        # Only checkpoints and overrides before this time decide the position.
        found = node_positions(
            self._session,
            TimeRange(at - timedelta(days=1), at),
            ids,
            self._moment.fixture_mode,
        )
        return {
            node: position.effective
            for node, position in found.items()
            if position.effective is not None
        }

    def node_places(
        self, nodes: Collection[str], window: TimeRange
    ) -> Mapping[str, tuple[Whereabouts, ...]]:
        """Follow the effective position of each node from the start of a window.

        A report applies from the time at which it was received. An operator's position covers
        every report until it is removed, so its times are read one by one.
        """
        ids = sorted(nodes)
        edges = [window.since, *self._authored_changes(ids, window)]
        reports = self._reported_changes(ids, window)
        found: dict[str, list[Whereabouts]] = {node: [] for node in ids}
        for at, end in zip(edges, (*edges[1:], window.until), strict=True):
            after = at + _INSTANT
            places = node_positions(
                self._session,
                TimeRange(after - timedelta(days=1), after),
                ids,
                self._moment.fixture_mode,
            )
            for node, listed in found.items():
                effective = places[node].effective
                listed.append(
                    Whereabouts(
                        at,
                        Spot(effective.latitude, effective.longitude) if effective else None,
                    )
                )
                if places[node].reason != "operator_override":
                    listed.extend(row for row in reports[node] if at < row.since < end)
        return {node: tuple(listed) for node, listed in found.items()}

    def _authored_changes(self, ids: Collection[str], window: TimeRange) -> list[datetime]:
        """List when an operator set or removed a position, and when an authored replay did."""
        received_at = ReplayPosition.payload["received_at"].as_string()
        known_at = func.greatest(
            ReplayPosition.observed_at, cast(received_at, DateTime(timezone=True))
        ).label("at")
        authored = [
            ReplayPosition.node.in_(ids),
            known_at > window.since,
            known_at < window.until,
        ]
        if not self._moment.fixture_mode:
            authored.append(ReplayPosition.payload["origin"].as_string() == "operator_override")
        removed = select(PositionRemovalRow.occurred_at).where(
            PositionRemovalRow.node_id.in_(ids),
            PositionRemovalRow.occurred_at > window.since,
            PositionRemovalRow.occurred_at < window.until,
        )
        times = union(select(known_at).where(*authored), removed).subquery()
        statement = select(times.c[0]).order_by(times.c[0])
        return [at for (at,) in self._bounded(statement, MAX_AUTHORED)]

    def _reported_changes(
        self, ids: Collection[str], window: TimeRange
    ) -> dict[str, list[Whereabouts]]:
        """Read the position after each report. A fallback counts only before any normal one."""
        report, effective = PositionCandidateRow, aliased(PositionCandidateRow)
        normal = aliased(PositionCandidateRow)
        superseded = exists().where(
            normal.node_id == report.node_id,
            normal.fallback.is_(False),
            normal.received_at <= report.received_at,
        )
        statement = (
            select(report.node_id, report.received_at, effective.latitude, effective.longitude)
            .join(effective, effective.id == report.effective_id)
            .where(
                report.node_id.in_(ids),
                report.received_at > window.since,
                report.received_at < window.until,
                or_(report.fallback.is_(False), ~superseded),
            )
            .order_by(report.node_id, report.received_at, report.id)
        )
        found: dict[str, list[Whereabouts]] = {node: [] for node in ids}
        for node, at, latitude, longitude in self._bounded(statement, MAX_POSITIONS):
            spot = Spot(latitude, longitude)
            if not found[node] or found[node][-1].spot != spot:
                found[node].append(Whereabouts(at, spot))
        return found

    def battery_levels(self, query: WorkspaceQuery, node: str) -> tuple[Level, ...]:
        """Read one level for each packet, from its first counted copy in the selection."""
        rows = self._select(query).receptions
        statement = (
            select(rows.c.packet, rows.c.received_at, TelemetryFact.value)
            .join(TelemetryFact, TelemetryFact.receipt_id == rows.c.id)
            .where(
                rows.c.counts_as_traffic,
                TelemetryFact.received_at >= query.range.since,
                TelemetryFact.received_at < query.range.until,
                TelemetryFact.node_id == node,
                TelemetryFact.metric == "battery_level",
                TelemetryFact.counts_as_traffic,
            )
            .ext(distinct_on(rows.c.packet))
            .order_by(rows.c.packet, rows.c.received_at, rows.c.id)
        )
        found = [Level(at, value) for _, at, value in self._bounded(statement, MAX_SAMPLES)]
        return tuple(sorted(found, key=lambda level: level.at))

    def weather_sites(self, cutoff: datetime) -> tuple[WeatherSite, ...]:
        """List the sites that existed at the cutoff.

        The clock of an authored replay stands still, so all of its sites are from after it.
        """
        return tuple(
            site
            for site in read_sites(self._session)
            if self._moment.fixture_mode or site.created_at <= cutoff
        )

    def weather(
        self, sites: Collection[str], window: TimeRange, cutoff: datetime
    ) -> Mapping[str, tuple[Batch, ...]]:
        return read_batches(self._session, sites, window, cutoff)

    def node_names(self, ids: Collection[str]) -> tuple[NamedItem, ...]:
        return tuple(
            NamedItem(id, name)
            for id, name in self._session.execute(
                select(NodeProjection.id, NodeProjection.name)
                .where(among(NodeProjection.id, ids))
                .order_by(code_point(NodeProjection.id))
            )
        )

    def _select(self, query: WorkspaceQuery) -> EvidenceSelection:
        if query not in self._selections:
            floor = self._moment.detail_floor
            if floor is not None and query.range.since < floor:
                raise DetailHistoryExpired("detail has retired for part of this interval")
            self._selections[query] = select_evidence(
                self._session, query, fixture_mode=self._moment.fixture_mode
            )
        return self._selections[query]

    def _bounded[*Values](self, statement: Select[*Values], limit: int) -> list[Row[*Values]]:
        """Read a complete list or fail. A cut list would give a wrong calculation."""
        with stream(self._session, statement.limit(limit + 1)) as rows:
            found = list(rows)
        if len(found) > limit:
            raise WorkspaceQueryTooLarge("the analysis exceeds its record budget")
        return found
