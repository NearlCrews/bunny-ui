"""Resolve explicit identity groups inside the caller's query snapshot."""

from dataclasses import asdict

from bunnyui.domain.identity_views import LinkedIdentityScope
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.workspace import WorkspaceQueryTooLarge
from bunnyui.storage.identity_tables import IdentityLinkMemberRow, IdentityLinkRow
from bunnyui.storage.models import NodeProjection
from sqlalchemy import select
from sqlalchemy.orm import Session

IDENTITY_DIMENSIONS = frozenset({"sender", "receiver", "heard", "node_id"})


def linked_scope(session: Session, node_id: str | None) -> LinkedIdentityScope | None:
    """Return at most one bounded, same-network/protocol active group."""
    if node_id is None:
        return None
    groups = list(
        session.scalars(
            select(IdentityLinkRow)
            .join(IdentityLinkMemberRow, IdentityLinkMemberRow.group_id == IdentityLinkRow.id)
            .join(NodeProjection, NodeProjection.id == IdentityLinkMemberRow.node_id)
            .where(
                IdentityLinkMemberRow.node_id == node_id,
                IdentityLinkRow.active.is_(True),
                IdentityLinkRow.network_id == NodeProjection.network_id,
                IdentityLinkRow.protocol == NodeProjection.protocol,
            )
            .limit(2)
        )
    )
    if not groups:
        return None
    if len(groups) != 1:
        raise WorkspaceQueryTooLarge("identity belongs to more than one active group")
    group = groups[0]
    rows = session.execute(
        select(IdentityLinkMemberRow.node_id, NodeProjection.network_id, NodeProjection.protocol)
        .join(NodeProjection, NodeProjection.id == IdentityLinkMemberRow.node_id)
        .where(
            IdentityLinkMemberRow.group_id == group.id,
        )
        .order_by(IdentityLinkMemberRow.node_id)
        .limit(33)
    ).all()
    if not 2 <= len(rows) <= 32 or any(
        network != group.network_id or protocol != group.protocol for _, network, protocol in rows
    ):
        raise WorkspaceQueryTooLarge("identity group exceeds its membership budget")
    members = tuple(node for node, _, _ in rows)
    return LinkedIdentityScope(node_id, group.id, group.revision, members)


def identity_marker(scopes: tuple[LinkedIdentityScope, ...]) -> str:
    """Membership changes do not require rewriting observations or advancing their cursor."""
    return selection_fingerprint([asdict(scope) for scope in scopes])


def summary_scopes(
    session: Session, filters: tuple[tuple[str, str], ...]
) -> tuple[LinkedIdentityScope, ...]:
    """Resolve only identity dimensions; a source or network never aliases a node."""
    identities = sorted({value for name, value in filters if name in IDENTITY_DIMENSIONS})
    return tuple(
        scope
        for value in identities
        for scope in (linked_scope(session, value),)
        if scope is not None
    )
