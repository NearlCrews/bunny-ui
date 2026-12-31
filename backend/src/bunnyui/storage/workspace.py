"""A cursor-consistent PostgreSQL workspace read adapter.

PostgreSQL counts every selected record before any list is cut to its output limit. A
read that cannot finish within its limits fails, and never returns partial totals.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from bunnyui.domain.observations import Cursor, Protocol, utc_now
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    FRESHNESS_THRESHOLDS,
    LINK_LIMIT,
    NODE_LIMIT,
    REFERENCE_TIME,
    TRAFFIC_LIMIT,
    Coverage,
    DetailHistoryExpired,
    Statistics,
    TimeRange,
    Workspace,
    WorkspaceBounds,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
    WorkspaceSource,
)
from bunnyui.domain.workspace_rules import NodeBudget, workspace_limitations
from bunnyui.storage import replay
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState, ReceptionFact
from bunnyui.storage.models import RuntimeState, SourceProjection
from bunnyui.storage.replay import ReplaySettings, decode_replay
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.source_state import projected_source_state
from bunnyui.storage.source_tables import (
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from bunnyui.storage.sql_workspace import among, stream, workspace_session
from bunnyui.storage.workspace_details import (
    connected_radios,
    matching_ids,
    positioned_nodes,
    read_nodes,
    read_traffic,
)
from bunnyui.storage.workspace_links import link_totals, read_links
from bunnyui.storage.workspace_selection import (
    in_fixture_mode,
    read_options,
    select_evidence,
    validate_filters,
)
from bunnyui.storage.workspace_statistics import (
    node_totals,
    source_total,
    top_senders,
    traffic_totals,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

SOURCE_LIMIT = 5_000
UNRECORDED = "No source coverage record for this interval."

type CoverageState = Literal["connected", "gap", "limited", "unknown"]


@dataclass(frozen=True)
class SourceReading:
    sources: tuple[WorkspaceSource, ...]
    connections: tuple[str, ...]
    coverage: tuple[Coverage, ...]
    dropped: dict[str, int]


def read_workspace(database: Database, query: WorkspaceQuery) -> Workspace:
    with workspace_session(database) as session:
        state = session.get(RuntimeState, 1)
        if state is None:
            raise RuntimeError("foundation state is missing")
        now = utc_now()
        default_range = (
            DEFAULT_RANGE if state.fixture_mode else TimeRange(now - timedelta(days=1), now)
        )
        if query.use_default_range:
            query = replace(query, range=default_range)
        floor = session.scalar(select(MaintenanceStateRow.detail_floor))
        if floor is not None and query.range.since < floor:
            raise DetailHistoryExpired("detail has retired for part of this interval")
        evidence = session.get(EvidenceState, 1)
        if evidence is None or evidence.version != EVIDENCE_VERSION or not evidence.ready:
            raise RuntimeError("workspace evidence is still being rebuilt")
        validate_filters(session, query.filters)
        return _compose(session, state, query, default_range, now)


def _compose(
    session: Session,
    state: RuntimeState,
    query: WorkspaceQuery,
    default_range: TimeRange,
    now: datetime,
) -> Workspace:
    fixture = state.fixture_mode
    selection = select_evidence(session, query, fixture_mode=fixture)
    reading = read_sources(session, query, fixture, now)
    traffic = traffic_totals(session, selection)
    nodes = node_totals(session, selection)
    matching = matching_ids(session, selection, NODE_LIMIT)
    totals = link_totals(session, selection)
    # Only an answer that must be cut needs to know which links to keep first.
    cut = nodes.needed > NODE_LIMIT or totals.links > LINK_LIMIT
    own = connected_radios(session, fixture) if cut else ()
    budget = NodeBudget(NODE_LIMIT)
    links = read_links(session, selection, totals, budget, matching, own)
    return Workspace(
        str(Cursor(state.epoch, state.sequence)),
        utc_now(),
        fixture,
        REFERENCE_TIME if fixture else now,
        query.range,
        default_range,
        query.filters,
        read_options(session, reading.connections, query.filters),
        read_nodes(session, selection, budget.included),
        reading.sources,
        links.links,
        read_traffic(session, selection, TRAFFIC_LIMIT),
        Statistics(
            nodes.matching,
            positioned_nodes(session, selection),
            traffic.logical_packets,
            traffic.receptions,
            traffic.excluded_observations,
            links.independent_samples,
            source_total(session, selection),
        ),
        traffic.timeline,
        top_senders(session, selection),
        reading.coverage,
        WorkspaceBounds(
            NODE_LIMIT,
            LINK_LIMIT,
            TRAFFIC_LIMIT,
            nodes.needed,
            links.total,
            traffic.traffic,
            nodes.needed > len(budget.included),
            links.total > len(links.links),
            traffic.traffic > TRAFFIC_LIMIT,
        ),
        workspace_limitations(fixture),
        dict(FRESHNESS_THRESHOLDS),
        selection.linked_identity,
    )


def read_sources(
    session: Session, query: WorkspaceQuery, fixture_mode: bool, now: datetime
) -> SourceReading:
    """Describe the selected sources, however many of them the selector list shows."""
    filters = query.filters
    config = {
        row.id: row
        for row in _bounded(session.scalars(select(SourceConfigurationRow).limit(SOURCE_LIMIT + 1)))
    }
    settings = session.get(ReplaySettings, "fixture") if fixture_mode else None
    authored = decode_replay(settings.payload if settings is not None else {})
    fallback = {*authored.connections, *((id, _configured(row)) for id, row in config.items())}
    connections = _connections(session, query.range, fixture_mode, fallback)
    statement = select(SourceProjection).order_by(SourceProjection.id).limit(SOURCE_LIMIT + 1)
    if filters.source is not None:
        statement = statement.where(SourceProjection.id == filters.source)
    if filters.protocol is not None:
        statement = statement.where(SourceProjection.protocol == filters.protocol)
    rows = [
        row
        for row in _bounded(session.scalars(statement))
        if filters.connection is None or filters.connection in connections.get(row.id, ())
    ]
    ids = {row.id for row in rows}
    health = {
        row.id: row
        for row in session.scalars(select(SourceHealthRow).where(among(SourceHealthRow.id, ids)))
    }
    windows = _source_windows(session, query, ids, config)
    coverage, dropped = _coverage(
        session,
        query.range,
        authored.coverage,
        set(config),
        windows,
    )
    return SourceReading(
        tuple(
            WorkspaceSource(
                row.id,
                row.name,
                Protocol(row.protocol).value,
                projected_source_state(row, config.get(row.id), health.get(row.id), now),
                tuple(row.capabilities),
                _shown_connection(connections.get(row.id, set()), filters.connection),
            )
            for row in rows
        ),
        tuple(sorted({value for values in connections.values() for value in values})),
        coverage,
        dropped,
    )


def _bounded[Row](rows: Iterable[Row]) -> list[Row]:
    found = list(rows)
    if len(found) > SOURCE_LIMIT:
        raise WorkspaceQueryTooLarge("workspace sources exceed the record budget")
    return found


def _connections(
    session: Session, period: TimeRange, fixture_mode: bool, fallback: Iterable[tuple[str, str]]
) -> dict[str, set[str]]:
    """Name each source's observed connections. Configuration only describes silent sources."""
    observed: dict[str, set[str]] = {}
    pairs = session.execute(
        select(ReceptionFact.source_id, ReceptionFact.connection)
        .where(
            ReceptionFact.received_at >= period.since,
            ReceptionFact.received_at < period.until,
            *in_fixture_mode(ReceptionFact.fixture, fixture_mode),
        )
        .distinct()
        .limit(SOURCE_LIMIT + 1)
    )
    for source, connection in _bounded(pairs):
        observed.setdefault(source, set()).add(connection)
    silent: dict[str, set[str]] = {}
    for source, connection in fallback:
        if source not in observed:
            silent.setdefault(source, set()).add(connection)
    return observed | silent


def _configured(row: SourceConfigurationRow) -> str:
    if row.kind not in {"direct", "meshcore"}:
        return "mqtt"
    transport = row.settings.get("transport")
    return (
        {"ble": "bluetooth", "tcp": "tcp", "serial": "serial"}.get(transport, "unknown")
        if isinstance(transport, str)
        else "unknown"
    )


def _shown_connection(values: set[str], selected: str | None) -> str:
    if selected is not None and selected in values:
        return selected
    if len(values) > 1:
        return "mixed"
    return next(iter(values), "unknown")


def _source_windows(
    session: Session,
    query: WorkspaceQuery,
    sources: set[str],
    configured: dict[str, SourceConfigurationRow],
) -> dict[str, list[TimeRange]]:
    network, period = query.filters.network, query.range
    if network is None:
        return {source: [period] for source in sources}
    runs = (
        select(
            SourceGenerationRow.source_id,
            SourceGenerationRow.network_id,
            SourceGenerationRow.started_at,
            func.lead(SourceGenerationRow.started_at)
            .over(
                partition_by=SourceGenerationRow.source_id,
                order_by=SourceGenerationRow.generation,
            )
            .label("ended_at"),
        )
        .where(among(SourceGenerationRow.source_id, sources))
        .subquery()
    )
    windows: dict[str, list[TimeRange]] = {}
    known: set[str] = set()
    for source, mesh, start, stop in session.execute(
        select(runs)
        .where(
            runs.c.started_at < period.until,
            or_(runs.c.ended_at.is_(None), runs.c.ended_at > period.since),
        )
        .order_by(runs.c.source_id, runs.c.started_at)
    ):
        known.add(source)
        if mesh != network:
            continue
        since, until = max(start, period.since), min(stop or period.until, period.until)
        if since >= until:
            continue
        intervals = windows.setdefault(source, [])
        if intervals and intervals[-1].until >= since:
            prior = intervals[-1]
            intervals[-1] = TimeRange(prior.since, max(prior.until, until))
        else:
            intervals.append(TimeRange(since, until))
    for source in sources - known:
        config = configured.get(source)
        if config is None or config.network_id == network:
            windows[source] = [period]
    return windows


def _coverage(
    session: Session,
    period: TimeRange,
    authored: Iterable[Coverage],
    configured: set[str],
    windows: dict[str, list[TimeRange]],
) -> tuple[tuple[Coverage, ...], dict[str, int]]:
    """Clip recorded intervals to the range, and mark the time that no record describes."""
    states: dict[str, CoverageState] = {
        "connected": "connected",
        "gap": "gap",
        "limited": "limited",
        "unknown": "unknown",
    }
    result = [
        clipped
        for interval in authored
        for window in windows.get(interval.source_id, ())
        if (clipped := _clip(interval, window)) is not None
    ]
    recorded: dict[str, list[Coverage]] = {}
    dropped: dict[str, int] = {}
    statement = (
        select(
            SourceCoverageRow.source_id,
            SourceCoverageRow.since,
            SourceCoverageRow.until,
            SourceCoverageRow.state,
            SourceCoverageRow.note,
            SourceCoverageRow.dropped_count,
        )
        .where(
            among(SourceCoverageRow.source_id, windows.keys()),
            SourceCoverageRow.since < period.until,
            SourceCoverageRow.until > period.since,
        )
        .order_by(SourceCoverageRow.since, SourceCoverageRow.id)
    )
    with stream(session, statement) as rows:
        for count, row in enumerate(rows, 1):
            _require_coverage_budget(len(result) + count)
            recorded.setdefault(row.source_id, []).append(
                Coverage(
                    row.source_id,
                    row.since,
                    row.until,
                    states.get(row.state, "unknown"),
                    row.note,
                    row.dropped_count,
                )
            )
            if row.dropped_count and any(
                window.since <= row.since < window.until for window in windows[row.source_id]
            ):
                dropped[row.source_id] = dropped.get(row.source_id, 0) + row.dropped_count
    for source in sorted(windows):
        for window in windows[source]:
            cursor = window.since
            for interval in recorded.get(source, ()):
                clipped = _clip(interval, window)
                if clipped is None:
                    continue
                if source in configured and clipped.since > cursor:
                    result.append(Coverage(source, cursor, clipped.since, "unknown", UNRECORDED))
                result.append(clipped)
                cursor = max(cursor, clipped.until)
            if source in configured and cursor < window.until:
                result.append(Coverage(source, cursor, window.until, "unknown", UNRECORDED))
            _require_coverage_budget(len(result))
    _require_coverage_budget(len(result))
    return tuple(result), dropped


def _clip(interval: Coverage, window: TimeRange) -> Coverage | None:
    since, until = max(window.since, interval.since), min(window.until, interval.until)
    if since >= until:
        return None
    return replace(
        interval,
        since=since,
        until=until,
        dropped_count=interval.dropped_count if since == interval.since else 0,
    )


def _require_coverage_budget(count: int) -> None:
    if count > replay.MAX_QUERY_RECORDS:
        raise WorkspaceQueryTooLarge("workspace source coverage exceeds the record budget")
