"""Bounded, operator-readable candidates for explicit identity links."""

from bunnyui.domain.identity_views import IdentityCandidatePage, IdentityLinkCandidate
from bunnyui.domain.observations import NodeNotFound
from bunnyui.storage.identity_tables import IdentityLinkMemberRow, IdentityLinkRow
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sql_workspace import code_point
from sqlalchemy import String, cast, func, literal, or_, select
from sqlalchemy.orm import Session


def read_candidates(
    session: Session, node_id: str, search: str, after: str | None, limit: int
) -> IdentityCandidatePage:
    anchor = session.get(NodeProjection, node_id)
    if anchor is None:
        raise NodeNotFound
    grouped = (
        select(IdentityLinkMemberRow.node_id)
        .join(IdentityLinkRow, IdentityLinkRow.id == IdentityLinkMemberRow.group_id)
        .where(IdentityLinkRow.active.is_(True))
    )
    native = func.coalesce(
        literal("!") + func.lpad(func.to_hex(NodeIdentityRow.native_id), 8, "0"),
        NodeIdentityRow.native_key,
    )
    statement = (
        select(NodeProjection, native.label("native_id"))
        .outerjoin(NodeIdentityRow, NodeIdentityRow.id == NodeProjection.id)
        .where(
            NodeProjection.id != node_id,
            NodeProjection.network_id == anchor.network_id,
            NodeProjection.protocol == anchor.protocol,
            NodeProjection.id.not_in(grouped),
        )
    )
    if search:
        folded = search.casefold()
        statement = statement.where(
            or_(
                func.strpos(NodeProjection.name_fold, folded) > 0,
                func.strpos(native, folded) > 0,
                func.strpos(cast(NodeIdentityRow.native_id, String), folded) > 0,
            )
        )
    if after is not None:
        statement = statement.where(code_point(NodeProjection.id) > after)
    rows = session.execute(statement.order_by(code_point(NodeProjection.id)).limit(limit + 1)).all()
    page = rows[:limit]
    return IdentityCandidatePage(
        tuple(
            IdentityLinkCandidate(node.id, node.name, native_id, node.watched)
            for node, native_id in page
        ),
        page[-1][0].id if len(rows) > limit else None,
    )
