"""Keyset inventory across projected nodes and verified source-only identities."""

from collections.abc import Sequence
from dataclasses import asdict
from typing import cast

from bunnyui.domain.fleet import FleetFilters, FleetRadio
from bunnyui.domain.observations import NodeNotFound
from bunnyui.domain.pages import Page, PageRequest, PageToken, selection_fingerprint
from bunnyui.domain.workspace import ProtocolName
from bunnyui.storage.database import Database
from bunnyui.storage.fleet_evidence import (
    Binding,
    Identity,
    bindings,
    firmware_reports,
    observations,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sql_workspace import (
    among,
    code_point,
    current_evidence,
    storable,
    workspace_session,
)
from sqlalchemy import String, case, column, false, func, or_, select, values
from sqlalchemy.orm import Session


def _selection(verified: Sequence[Binding], filters: FleetFilters):
    node, identity = NodeProjection, NodeIdentityRow
    native = case(
        (
            identity.native_id.is_not(None),
            func.concat("!", func.lpad(func.to_hex(identity.native_id), 8, "0")),
        ),
        else_=identity.native_key,
    )
    projected = select(
        node.id, node.name, node.name_fold, node.protocol, node.network_id, native.label("native")
    ).outerjoin(identity, identity.id == node.id)
    bound = {binding.target.id: binding.target for binding in verified}
    if bound:
        # SQL pages the union so a verified source is visible before it hears its first packet.
        extra = (
            values(
                *(
                    column(key, String)
                    for key in ("id", "name", "name_fold", "protocol", "network_id", "native")
                )
            )
            .data(
                [
                    (t.id, t.name, t.name.casefold(), t.protocol, t.network_id, t.native_id)
                    for t in bound.values()
                ]
            )
            .cte("bound_radio")
        )
        population = projected.union_all(
            select(extra).where(~select(node.id).where(node.id == extra.c.id).exists())
        ).subquery()
    else:
        population = projected.subquery()
    rows = population.c
    stmt = select(rows.id, rows.name, rows.protocol, rows.network_id, rows.native)
    if filters.protocol:
        stmt = stmt.where(rows.protocol == filters.protocol)
    if filters.network is not None:
        stmt = stmt.where(
            rows.network_id == filters.network if storable(filters.network) else false()
        )
    if filters.attachment:
        match = among(rows.id, bound)
        stmt = stmt.where(match if filters.attachment == "bound" else ~match)
    if filters.search:
        search = filters.search.casefold()
        stmt = stmt.where(
            or_(
                rows.name_fold.contains(search, autoescape=True),
                func.lower(rows.native).contains(search, autoescape=True),
                func.lower(rows.id).contains(search, autoescape=True),
            )
            if storable(search)
            else false()
        )
    return stmt


def _radios(
    session: Session, targets: list[Identity], verified: list[Binding], fixture: bool
) -> tuple[FleetRadio, ...]:
    if not targets:
        return ()
    paths = observations(session, [node.id for node in targets], fixture)
    reports = firmware_reports(session, targets)
    result: list[FleetRadio] = []
    for target in targets:
        sources = paths.get(target.id, [])
        last = max(
            (path.reported_at for path in sources if path.reported_at is not None), default=None
        )
        firmware = reports.get(target.id, [])
        connections = [binding for binding in verified if binding.target.id == target.id]
        for binding in connections:
            report = binding.firmware
            if report is None:
                continue
            previous = next((item for item in firmware if item.source_id == report.source_id), None)
            if previous is not None:
                if report.reported_at is None:
                    if previous.version == report.version:
                        continue
                elif previous.reported_at is not None and previous.reported_at > report.reported_at:
                    continue
                elif (
                    previous.reported_at != report.reported_at or previous.version == report.version
                ):
                    firmware.remove(previous)
            firmware.append(report)
        result.append(
            FleetRadio(
                target.id,
                target.name,
                target.protocol,
                target.network_id,
                target.native_id,
                last,
                (*[binding.source for binding in connections], *sources),
                tuple(firmware),
            )
        )
    return tuple(result)


class PostgresFleetRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def fleet(self, filters: FleetFilters, page: PageRequest) -> Page[FleetRadio]:
        token = PageToken.decode(page.cursor) if page.cursor else None
        digest = selection_fingerprint(asdict(filters))
        with workspace_session(self._database) as session:
            state, cursor = current_evidence(session)
            changed = (
                token.validate(kind="fleet", current=cursor, filter_digest=digest, period=None)
                if token
                else False
            )
            verified = bindings(session)
            base = _selection(verified, filters).subquery()
            total = session.scalar(select(func.count()).select_from(base)) or 0
            stmt = select(base).order_by(code_point(base.c.id)).limit(page.limit + 1)
            if token:
                stmt = stmt.where(code_point(base.c.id) > token.last_key[0])
            rows = session.execute(stmt).all()
            targets = [
                Identity(
                    row.id, row.name, cast(ProtocolName, row.protocol), row.network_id, row.native
                )
                for row in rows[: page.limit]
            ]
            next_cursor = (
                PageToken(
                    "fleet", token.started_at if token else cursor, digest, None, (targets[-1].id,)
                ).encode()
                if len(rows) > page.limit
                else None
            )
            return Page(
                str(cursor),
                _radios(session, targets, verified, state.fixture_mode),
                total,
                next_cursor,
                changed,
            )

    def radio(self, id: str) -> FleetRadio:
        if not 1 <= len(id) <= 120 or not storable(id):
            raise NodeNotFound
        with workspace_session(self._database) as session:
            state, _ = current_evidence(session)
            verified = bindings(session)
            base = _selection(verified, FleetFilters()).subquery()
            row = session.execute(select(base).where(base.c.id == id)).one_or_none()
            if row is None:
                raise NodeNotFound
            target = Identity(
                id, row.name, cast(ProtocolName, row.protocol), row.network_id, row.native
            )
            return _radios(session, [target], verified, state.fixture_mode)[0]
