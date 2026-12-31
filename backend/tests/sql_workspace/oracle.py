"""The in-memory domain composition, kept as an independent answer for SQL reads."""

from dataclasses import replace
from datetime import datetime

from bunnyui.domain.observations import Cursor, Node, Protocol, Source
from bunnyui.domain.positions import OverrideRemoval
from bunnyui.domain.workspace import ReplayBatch, Workspace, WorkspaceQuery
from bunnyui.domain.workspace_query import build_workspace
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import read_ingestion
from bunnyui.storage.models import NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.replay import load_replay
from bunnyui.storage.source_state import projected_source_state
from bunnyui.storage.source_tables import (
    NetworkRow,
    PositionRemovalRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from bunnyui.storage.workspace_details import connected_radios
from sqlalchemy import select


def expected_workspace(database: Database, query: WorkspaceQuery, now: datetime) -> Workspace:
    """Load every record and apply the domain rules to them, without configured coverage."""
    with database.session("REPEATABLE READ") as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        config = {row.id: row for row in session.scalars(select(SourceConfigurationRow))}
        health = {row.id: row for row in session.scalars(select(SourceHealthRow))}
        nodes = tuple(
            Node(
                row.id, row.name, Protocol(row.protocol), row.network_id, row.source_id, row.watched
            )
            for row in session.scalars(select(NodeProjection).order_by(NodeProjection.id))
        )
        sources = tuple(
            Source(
                row.id,
                row.name,
                Protocol(row.protocol),
                projected_source_state(row, config.get(row.id), health.get(row.id), now),
                tuple(row.capabilities),
                config[row.id].network_id if row.id in config else None,
            )
            for row in session.scalars(select(SourceProjection).order_by(SourceProjection.id))
        )
        fixture = load_replay(
            session, query.range.since, query.range.until, fixture=state.fixture_mode
        )
        ingested = read_ingestion(session, query)
        observed = set(ingested.connections) | {
            (row.source_id, row.connection) for row in fixture.receptions
        }
        active = {source for source, _connection in observed}
        # Every configured source in these tests uses MQTT.
        fallback = set(fixture.connections) | {(id, "mqtt") for id in config}
        batch = ReplayBatch(
            fixture.packets + ingested.packets,
            fixture.receptions + ingested.receptions,
            fixture.positions + ingested.positions,
            fixture.links + ingested.links,
            fixture.coverage,
            tuple(sorted(observed | {pair for pair in fallback if pair[0] not in active})),
        )
        removals = tuple(
            OverrideRemoval(row.id, row.node_id, row.occurred_at)
            for row in session.scalars(select(PositionRemovalRow))
        )
        return build_workspace(
            str(Cursor(state.epoch, state.sequence)),
            nodes,
            sources,
            batch,
            query,
            removals=removals,
            fixture=state.fixture_mode,
            configured_networks=tuple(session.scalars(select(NetworkRow.id))),
            # Settings and authored receptions name these radios. The domain only uses them.
            own=frozenset(connected_radios(session, state.fixture_mode)),
        )


def assert_parity(database: Database, query: WorkspaceQuery, now: datetime) -> Workspace:
    """Compare each part by itself, so that a failure names the part that differs."""
    actual = PostgresObservationRepository(database).read_workspace(query)
    expected = expected_workspace(database, query, now)
    configured = {row.id for row in actual.sources} if not actual.fixture else set[str]()
    recorded = tuple(row for row in actual.coverage if row.source_id not in configured)
    # The domain sees evidence alone. These facts come from settings and from identities.
    compared = replace(
        actual,
        nodes=tuple(
            replace(node, own_source_id=None, native_id=None, battery=None) for node in actual.nodes
        ),
    )
    for name in (
        "cursor",
        "fixture",
        "range",
        "filters",
        "options",
        "statistics",
        "bounds",
        "timeline",
        "nodes",
        "sources",
        "links",
        "traffic",
        "limitations",
        "freshness_thresholds",
    ):
        assert getattr(compared, name) == getattr(expected, name), (name, query)
    assert recorded == expected.coverage, query
    return replace(actual, coverage=recorded)
