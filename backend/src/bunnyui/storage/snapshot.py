"""A cursor-consistent PostgreSQL overview of the current catalog.

PostgreSQL counts each complete collection, and only a bounded part of it is loaded. The
memory and the size of a snapshot therefore do not grow with what it leaves out. Counting does.
"""

from collections.abc import Callable
from datetime import datetime
from typing import cast

from bunnyui.domain.observations import (
    Cursor,
    Link,
    ListedNode,
    Node,
    Protocol,
    Snapshot,
    SnapshotBounds,
    Source,
)
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import WorkQuarantineRow
from bunnyui.storage.models import (
    Base,
    CommittedWork,
    LinkProjection,
    NodeProjection,
    RuntimeState,
    SourceProjection,
)
from bunnyui.storage.movements import recent_rule_request_at
from bunnyui.storage.partition_maintenance import partition_headroom
from bunnyui.storage.source_state import LISTED, projected_source_state
from bunnyui.storage.source_tables import NodeIdentityRow, SourceConfigurationRow, SourceHealthRow
from bunnyui.storage.sql_workspace import among
from sqlalchemy import ColumnElement, ScalarSelect, func, select
from sqlalchemy.orm import Session, load_only

NODE_LIMIT = 5_000
SOURCE_LIMIT = 5_000
LINK_LIMIT = 5_000


def read_snapshot(database: Database, clock: Callable[[], datetime]) -> Snapshot:
    with database.session("REPEATABLE READ") as session:
        state = session.get(RuntimeState, 1)
        if state is None:
            raise RuntimeError("foundation state is missing")
        now = clock()
        total_nodes, total_sources, total_links = session.execute(
            select(_count(NodeProjection), _count(SourceProjection, LISTED), _count(LinkProjection))
        ).one()
        nodes = _read_nodes(session)
        sources = _read_sources(session, now)
        links = _read_links(session, nodes)
        pending, aggregate_oldest = session.execute(
            select(func.count(), func.min(CommittedWork.created_at))
            .select_from(CommittedWork)
            .where(CommittedWork.processed_at.is_(None))
        ).one()
        oldest = cast(datetime | None, aggregate_oldest)
        quarantined = session.scalar(select(func.count()).select_from(WorkQuarantineRow)) or 0
        return Snapshot(
            str(Cursor(state.epoch, state.sequence)),
            now,
            state.fixture_mode,
            nodes,
            sources,
            links,
            state.transmissions_paused,
            pending,
            oldest,
            max(0.0, (now - oldest).total_seconds()) if oldest is not None else None,
            quarantined,
            partition_headroom(session, now.date()).days,
            SnapshotBounds(
                NODE_LIMIT,
                SOURCE_LIMIT,
                LINK_LIMIT,
                total_nodes,
                total_sources,
                total_links,
                total_nodes > len(nodes),
                total_sources > len(sources),
                total_links > len(links),
            ),
            rule_sent_at=None if state.fixture_mode else recent_rule_request_at(session, now),
            messages_cursor=str(Cursor(state.epoch, state.messages_sequence)),
        )


def _count(table: type[Base], *where: ColumnElement[bool]) -> ScalarSelect[int]:
    return select(func.count()).select_from(table).where(*where).scalar_subquery()


def _read_nodes(session: Session) -> tuple[ListedNode, ...]:
    rows = session.execute(
        select(
            NodeProjection.id,
            NodeProjection.name,
            NodeProjection.protocol,
            NodeProjection.network_id,
            NodeProjection.source_id,
            NodeProjection.watched,
            NodeIdentityRow.native_id,
            NodeIdentityRow.native_key,
        )
        .outerjoin(NodeIdentityRow, NodeIdentityRow.id == NodeProjection.id)
        .order_by(NodeProjection.id)
        .limit(NODE_LIMIT)
    )
    return tuple(
        ListedNode(
            row.id,
            row.name,
            Protocol(row.protocol),
            row.network_id,
            row.source_id,
            row.watched,
            f"!{row.native_id:08x}" if row.native_id is not None else row.native_key,
        )
        for row in rows
    )


def _read_sources(session: Session, now: datetime) -> tuple[Source, ...]:
    """Read configuration and health for the listed sources only, and never a credential."""
    rows = session.scalars(
        select(SourceProjection).where(LISTED).order_by(SourceProjection.id).limit(SOURCE_LIMIT)
    ).all()
    ids = {row.id for row in rows}
    config = {
        row.id: row
        for row in session.scalars(
            select(SourceConfigurationRow)
            .options(
                load_only(
                    SourceConfigurationRow.generation,
                    SourceConfigurationRow.settings,
                    SourceConfigurationRow.network_id,
                    raiseload=True,
                )
            )
            .where(among(SourceConfigurationRow.id, ids))
        )
    }
    health = {
        row.id: row
        for row in session.scalars(select(SourceHealthRow).where(among(SourceHealthRow.id, ids)))
    }
    return tuple(
        Source(
            row.id,
            row.name,
            Protocol(row.protocol),
            projected_source_state(row, config.get(row.id), health.get(row.id), now),
            tuple(row.capabilities),
            config[row.id].network_id if row.id in config else None,
        )
        for row in rows
    )


def _read_links(session: Session, nodes: tuple[Node, ...]) -> tuple[Link, ...]:
    """List only links whose transmitter, receiver, and reporter are all in the node list."""
    if not nodes:
        return ()
    # The node list is a prefix of the ID order, and every endpoint is a stored node. An
    # endpoint is therefore listed exactly when it does not sort after the last listed node.
    last = nodes[-1].id
    rows = session.execute(
        select(
            LinkProjection.id,
            LinkProjection.transmitter,
            LinkProjection.receiver,
            LinkProjection.reporter,
            LinkProjection.source_id,
            LinkProjection.evidence,
            LinkProjection.snr_db,
            LinkProjection.observed_at,
        )
        .where(
            LinkProjection.transmitter <= last,
            LinkProjection.receiver <= last,
            LinkProjection.reporter <= last,
        )
        .order_by(LinkProjection.id)
        .limit(LINK_LIMIT)
    )
    return tuple(
        Link(
            row.id,
            row.transmitter,
            row.receiver,
            row.reporter,
            row.source_id,
            row.evidence,
            row.snr_db,
            row.observed_at,
        )
        for row in rows
    )
