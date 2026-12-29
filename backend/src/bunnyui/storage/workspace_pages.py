"""Keyset traversal over the same SQL selection used by workspace totals."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import islice
from typing import cast

from bunnyui.domain.observations import Cursor, NodeNotFound, utc_now
from bunnyui.domain.pages import (
    InvalidPageToken,
    Page,
    PageKind,
    PageRequest,
    PageToken,
    query_fingerprint,
    selection_fingerprint,
)
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    DetailHistoryExpired,
    DetailKind,
    DetailRow,
    SourceOption,
    TimeRange,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import REPORTED_NEIGHBOR
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState, PacketFact
from bunnyui.storage.identity_links import identity_marker
from bunnyui.storage.models import NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.source_state import LISTED
from bunnyui.storage.source_tables import NetworkRow
from bunnyui.storage.sql_workspace import code_point, storable, workspace_session
from bunnyui.storage.workspace_details import matching_ids, read_nodes, read_traffic, reception_view
from bunnyui.storage.workspace_links import (
    NEIGHBOR_SAMPLE_LIMIT,
    link_groups,
    link_totals,
    link_view,
    neighbor_samples,
)
from bunnyui.storage.workspace_selection import EvidenceSelection, select_evidence, validate_filters
from bunnyui.storage.workspace_statistics import packet_groups
from sqlalchemy import DateTime, func, literal, select, tuple_, union
from sqlalchemy.orm import Session

# Older detail cursors name no revision, so nothing shows that their list is unchanged. No
# stored revision has this marker, so each later page of such a traversal reports a change.
_UNKNOWN_REVISION = selection_fingerprint(["detail_revision", None])


def _revision_marker(revision: int) -> str:
    """Name the detail that maintenance had left when a traversal began."""
    return selection_fingerprint(["detail_revision", revision])


def _current(session: Session) -> tuple[RuntimeState, Cursor]:
    state = session.get(RuntimeState, 1)
    if state is None:
        raise RuntimeError("runtime state is missing")
    evidence = session.get(EvidenceState, 1)
    if evidence is None or evidence.version != EVIDENCE_VERSION or not evidence.ready:
        raise RuntimeError("workspace evidence is still being rebuilt")
    return state, Cursor(state.epoch, state.sequence)


def _next(
    kind: PageKind,
    cursor: Cursor,
    token: PageToken | None,
    digest: str,
    period: TimeRange | None,
    key: tuple[str, ...] | None,
    marker: str | None = None,
) -> str | None:
    """Continue a traversal. Both the cursor and the marker describe its first page."""
    started = token.started_at if token else cursor
    return PageToken(kind, started, digest, period, key, marker).encode() if key else None


class PostgresWorkspacePageRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def details(
        self, kind: DetailKind, query: WorkspaceQuery, page: PageRequest, subject: str | None = None
    ) -> Page[DetailRow]:
        if kind == "receptions" and (
            subject is None or not 1 <= len(subject) <= 120 or not storable(subject)
        ):
            raise NodeNotFound("packet is unavailable")
        token = PageToken.decode(page.cursor) if page.cursor else None
        if token is not None and token.kind != kind:
            # Another list can allow a longer range than a detail query accepts below.
            raise InvalidPageToken("page cursor belongs to another list")
        digest = query_fingerprint(query.filters, subject=subject)
        with workspace_session(self._database) as session:
            state, cursor = _current(session)
            if query.use_default_range:
                now = utc_now()
                period = (
                    token.range
                    if token
                    else DEFAULT_RANGE
                    if state.fixture_mode
                    else TimeRange(now - timedelta(days=1), now)
                )
                if period is None:
                    raise InvalidPageToken("detail cursor has no time range")
                query = replace(query, range=period)
            changed = (
                token.validate(kind=kind, current=cursor, filter_digest=digest, period=query.range)
                if token
                else False
            )
            maintenance = session.get(MaintenanceStateRow, 1)
            if maintenance is None:
                raise RuntimeError("maintenance state is missing")
            floor = maintenance.detail_floor
            if floor is not None and query.range.since < floor:
                raise DetailHistoryExpired("detail has retired for part of this interval")
            # Maintenance removes detail without an event, so the cursor alone cannot show it.
            # This read shares the snapshot of the rows below.
            validate_filters(session, query.filters)
            selection = select_evidence(session, query, fixture_mode=state.fixture_mode)
            scope = selection.linked_identity
            marker = selection_fingerprint(
                [
                    _revision_marker(maintenance.detail_revision),
                    identity_marker((scope,) if scope else ()),
                ]
            )
            origin = (token.data_marker or _UNKNOWN_REVISION) if token else marker
            changed = changed or origin != marker
            after = token.last_key if token else None
            if kind == "nodes":
                total = (
                    session.scalar(select(func.count()).select_from(selection.nodes.subquery()))
                    or 0
                )
                ids = matching_ids(
                    session, selection, page.limit + 1, after=after[0] if after else None
                )
                items = read_nodes(session, selection, ids[: page.limit])
                key = (items[-1].id,) if len(ids) > page.limit else None
            elif kind == "traffic":
                total = (
                    session.scalar(select(func.count()).select_from(packet_groups(selection))) or 0
                )
                before = (datetime.fromisoformat(after[0]), after[1]) if after else None
                rows = read_traffic(session, selection, page.limit + 1, before=before)
                items = rows[: page.limit]
                key = (
                    (items[-1].received_at.isoformat(), items[-1].id)
                    if len(rows) > page.limit
                    else None
                )
            elif kind == "links":
                totals = link_totals(session, selection)
                if totals.neighbor_samples > NEIGHBOR_SAMPLE_LIMIT:
                    raise WorkspaceQueryTooLarge(
                        "workspace links exceed the neighbor sample budget"
                    )
                with closing(
                    link_groups(
                        session, selection, after=cast(tuple[str, str, str, str, str] | None, after)
                    )
                ) as groups:
                    selected = list(islice(groups, page.limit + 1))
                visible = selected[: page.limit]
                # Folding streams every neighbor signal, so a page without one skips it.
                wanted = {row.key for row in visible if row.key[4] == REPORTED_NEIGHBOR}
                folds = neighbor_samples(session, selection, wanted).folds if wanted else {}
                items = tuple(link_view(row, folds.get(row.key), query.range) for row in visible)
                total = totals.links
                key = visible[-1].key if len(selected) > page.limit else None
            else:
                packet = session.get(PacketFact, subject)
                if packet is None or (packet.fixture and not state.fixture_mode):
                    raise NodeNotFound("packet is unavailable")
                items, total, key = _receptions(session, selection, cast(str, subject), page, after)
            return Page(
                str(cursor),
                tuple(items),
                total,
                _next(kind, cursor, token, digest, query.range, key, origin),
                changed,
                query.range,
                scope,
            )

    def sources(self, page: PageRequest) -> Page[SourceOption]:
        statement = select(SourceProjection.id, SourceProjection.name).where(LISTED)
        with workspace_session(self._database) as session:
            cursor, changed, token = self._catalog_context(session, "sources", page)
            total = (
                session.scalar(select(func.count()).select_from(SourceProjection).where(LISTED))
                or 0
            )
            if token:
                statement = statement.where(code_point(SourceProjection.id) > token.last_key[0])
            rows = session.execute(
                statement.order_by(code_point(SourceProjection.id)).limit(page.limit + 1)
            ).all()
            items = tuple(SourceOption(row.id, row.name) for row in rows[: page.limit])
            key = (items[-1].id,) if len(rows) > page.limit else None
            return Page(
                str(cursor),
                items,
                total,
                _next("sources", cursor, token, selection_fingerprint("sources"), None, key),
                changed,
            )

    def networks(self, page: PageRequest) -> Page[str]:
        known = union(
            select(NodeProjection.network_id.label("id")), select(NetworkRow.id.label("id"))
        ).subquery()
        with workspace_session(self._database) as session:
            cursor, changed, token = self._catalog_context(session, "networks", page)
            total = session.scalar(select(func.count()).select_from(known)) or 0
            statement = select(known.c.id)
            if token:
                statement = statement.where(code_point(known.c.id) > token.last_key[0])
            rows = list(
                session.scalars(statement.order_by(code_point(known.c.id)).limit(page.limit + 1))
            )
            items = tuple(rows[: page.limit])
            key = (items[-1],) if len(rows) > page.limit else None
            return Page(
                str(cursor),
                items,
                total,
                _next("networks", cursor, token, selection_fingerprint("networks"), None, key),
                changed,
            )

    @staticmethod
    def _catalog_context(
        session: Session, kind: PageKind, page: PageRequest
    ) -> tuple[Cursor, bool, PageToken | None]:
        _, cursor = _current(session)
        token = PageToken.decode(page.cursor) if page.cursor else None
        changed = (
            token.validate(
                kind=kind, current=cursor, filter_digest=selection_fingerprint(kind), period=None
            )
            if token
            else False
        )
        return cursor, changed, token


def _receptions(
    session: Session,
    selection: EvidenceSelection,
    subject: str,
    page: PageRequest,
    after: tuple[str, ...] | None,
) -> tuple[tuple[DetailRow, ...], int, tuple[str, ...] | None]:
    rows = selection.receptions
    base = rows.c.packet == subject
    total = session.scalar(select(func.count()).select_from(rows).where(base)) or 0
    statement = select(rows).where(base)
    if after:
        counted, at, id = after
        order = tuple_(rows.c.counts_as_traffic, rows.c.received_at, code_point(rows.c.id))
        statement = statement.where(
            order
            < tuple_(
                literal(counted == "1"),
                literal(datetime.fromisoformat(at), DateTime(timezone=True)),
                literal(id),
            )
        )
    found = (
        session.execute(
            statement.order_by(
                rows.c.counts_as_traffic.desc(),
                rows.c.received_at.desc(),
                code_point(rows.c.id).desc(),
            ).limit(page.limit + 1)
        )
        .mappings()
        .all()
    )
    items = tuple(reception_view(row) for row in found[: page.limit])
    key = (
        (
            "1" if items[-1].counts_as_traffic else "0",
            items[-1].received_at.isoformat(),
            items[-1].id,
        )
        if len(found) > page.limit
        else None
    )
    return items, total, key
