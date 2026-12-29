"""Explicit groups combine reads, while immutable detail and summaries remain separable."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.pages import PageRequest
from bunnyui.domain.rollups import Grain, RollupFamily, RollupSelection
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.history import PostgresHistoryRepository
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.workspace import read_workspace
from bunnyui.storage.workspace_pages import PostgresWorkspacePageRepository
from sqlalchemy import delete, select

from backend.tests.history_api.support import node_row, source_row
from backend.tests.retention.support import (
    DAY,
    NEXT_DAY,
    at,
    compute,
    link,
    packet,
    reception,
    store,
)

pytestmark = pytest.mark.integration
OLD, NEW, OBSERVER = "linked-old", "linked-new", "linked-observer"
PERIOD = TimeRange(DAY, NEXT_DAY)


def seeded(database: Database) -> PostgresIdentityRepository:
    store(database, source_row())
    old = node_row(OLD, "Previous radio")
    old.watched = True
    store(database, old, node_row(NEW, "Current radio"), node_row(OBSERVER))
    store(
        database,
        packet("old-packet", sender=OLD),
        packet("new-packet", sender=NEW),
        reception("old-live", "old-packet", at(1), receiver=OBSERVER),
        reception(
            "old-retained",
            "old-packet",
            at(23.5),
            receiver=OBSERVER,
            counts_as_traffic=False,
            ingest_class="broker_retained",
        ),
        reception("new-live", "new-packet", at(23), receiver=OBSERVER),
        link("old-link", at(1), transmitter=OLD, receiver=OBSERVER, reporter=OBSERVER),
        link("new-link", at(23), transmitter=NEW, receiver=OBSERVER, reporter=OBSERVER),
    )
    return PostgresIdentityRepository(database)


def query(node: str = OLD, *, watched: bool | None = None, search: str = "") -> WorkspaceQuery:
    return WorkspaceQuery(WorkspaceFilters(node=node, watched=watched, search=search), PERIOD)


def test_linked_workspace_combines_evidence_without_changing_ids_watches_or_freshness(
    database: Database,
) -> None:
    repository = seeded(database)
    before = read_workspace(database, query())
    assert before.statistics.logical_packets == 1 and before.linked_identity is None
    group = repository.link((OLD, NEW), "owner", str(uuid4()))
    workspace = read_workspace(database, query())
    assert workspace.filters.node == OLD
    assert workspace.linked_identity is not None
    assert workspace.linked_identity.members == tuple(sorted((OLD, NEW)))
    assert workspace.linked_identity.group_id == group.id
    assert workspace.statistics.logical_packets == 2
    assert workspace.statistics.receptions == 2 and workspace.statistics.excluded_observations == 1
    assert workspace.statistics.nodes == 2
    assert {row.sender for row in workspace.traffic} == {OLD, NEW}
    assert {row.transmitter for row in workspace.links} == {OLD, NEW}
    nodes = {row.id: row for row in workspace.nodes}
    assert nodes[OLD].watched and not nodes[NEW].watched
    assert nodes[OLD].last_heard == at(1) and nodes[OLD].freshness == "stale"
    assert nodes[NEW].last_heard == at(23) and nodes[NEW].freshness == "fresh"
    assert nodes[OBSERVER].context_only
    assert not nodes[OLD].context_only and not nodes[NEW].context_only
    # Other selectors continue to narrow the original identities independently.
    watched = read_workspace(database, query(watched=True))
    assert {row.sender for row in watched.traffic} == {OLD}
    assert read_workspace(database, query(search="Previous")).traffic == before.traffic
    repository.unlink(group.id, group.revision, "owner", str(uuid4()))
    after = read_workspace(database, query())
    assert after.traffic == before.traffic and after.statistics == before.statistics
    assert after.linked_identity is None
    with database.session() as session:
        assert set(session.scalars(select(PacketFact.sender))) == {OLD, NEW}
        assert {row.id: row.watched for row in session.scalars(select(NodeProjection))} == {
            OLD: True,
            NEW: False,
            OBSERVER: False,
        }


def test_pages_are_bounded_and_mark_membership_changes_without_observation_events(
    database: Database,
) -> None:
    repository = seeded(database)
    group = repository.link((OLD, NEW), "owner", str(uuid4()))
    pages = PostgresWorkspacePageRepository(database)
    first = pages.details("traffic", query(), PageRequest(1))
    assert first.total == 2 and first.next_cursor and not first.changed_since_start
    assert first.linked_identity is not None
    second = pages.details("traffic", query(), PageRequest(1, first.next_cursor))
    assert second.total == 2 and not second.changed_since_start and second.next_cursor is None
    assert {first.items[0].id, second.items[0].id} == {"old-packet", "new-packet"}
    repository.unlink(group.id, group.revision, "owner", str(uuid4()))
    independent = pages.details("traffic", query(), PageRequest(1, first.next_cursor))
    assert independent.cursor == first.cursor
    assert independent.changed_since_start and independent.linked_identity is None
    assert independent.total == 1 and independent.items[0].id == "old-packet"
    replacement = repository.link((OLD, NEW), "owner", str(uuid4()))
    relinked = pages.details("traffic", query(), PageRequest(1, first.next_cursor))
    assert relinked.changed_since_start and relinked.linked_identity is not None
    assert relinked.linked_identity.group_id == replacement.id != group.id


def test_linked_summary_history_survives_detail_retirement_and_unlinks_exactly(
    database: Database,
) -> None:
    repository = seeded(database)
    compute(database, NEXT_DAY + timedelta(minutes=6))
    # Raw detail can expire without losing either immutable summary identity.
    with database.session() as session:
        session.execute(delete(ReceptionFact))
        session.execute(delete(PacketFact))
    history = PostgresHistoryRepository(database)
    selection = RollupSelection(
        RollupFamily.PACKETS, Grain.DAILY, DAY, NEXT_DAY, "sender", (("sender", OLD),)
    )
    separate = history.summaries(selection, PageRequest())
    assert len(separate.items) == 1 and separate.items[0].dimensions["sender"] == OLD
    group = repository.link((OLD, NEW), "owner", str(uuid4()))
    first = history.summaries(selection, PageRequest(1))
    assert first.next_cursor and not first.changed_since_start
    assert first.linked_identities[0].members == tuple(sorted((OLD, NEW)))
    second = history.summaries(selection, PageRequest(1, first.next_cursor))
    assert {row.dimensions["sender"] for row in (*first.items, *second.items)} == {OLD, NEW}
    assert all(row.measures["packets"] == 1 for row in (*first.items, *second.items))
    repository.unlink(group.id, group.revision, "owner", str(uuid4()))
    resumed = history.summaries(selection, PageRequest(1, first.next_cursor))
    assert resumed.changed_since_start and resumed.linked_identities == ()
    restored = history.summaries(selection, PageRequest())
    assert restored.items == separate.items
