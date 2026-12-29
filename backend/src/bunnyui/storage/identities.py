"""Transactional key review and reversible groups retain original observation IDs."""

import base64
from dataclasses import asdict
from datetime import datetime
from typing import Any
from uuid import uuid7

from bunnyui.domain.identity import KeyEvidence, KeyTrust, LinkMember, pin_key, validate_link_group
from bunnyui.domain.identity_views import (
    IdentityCandidatePage,
    IdentityHistoryEntry,
    IdentityHistoryPage,
    IdentityKeyView,
    IdentityLinkPage,
    IdentityLinkView,
)
from bunnyui.domain.observations import NodeNotFound, Protocol, utc_now
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.sources import SourceError
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.identity_candidates import read_candidates
from bunnyui.storage.identity_keys import key_view, load_key_state, save_key_state
from bunnyui.storage.identity_tables import (
    IdentityHistoryRow,
    IdentityLinkMemberRow,
    IdentityLinkRow,
    IdentityTrustRow,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sources import release_request
from bunnyui.storage.sql_workspace import workspace_session
from sqlalchemy import select
from sqlalchemy.orm import Session


def _encoded(value: bytes | None) -> str | None:
    return base64.b64encode(value).decode() if value is not None else None


def _key_result(value: dict[str, Any]) -> IdentityKeyView:
    data = dict(value)
    if data.get("updated_at") is not None:
        data["updated_at"] = datetime.fromisoformat(data["updated_at"])
    return IdentityKeyView(**data)


def _link_result(value: dict[str, Any]) -> IdentityLinkView:
    return IdentityLinkView(
        value["id"],
        value["revision"],
        value["network_id"],
        value["protocol"],
        tuple(value["members"]),
        value["active"],
        datetime.fromisoformat(value["created_at"]),
        datetime.fromisoformat(value["updated_at"]),
    )


def _remember(
    session: Session, key: str, fingerprint: str, value: IdentityKeyView | IdentityLinkView
) -> None:
    data = asdict(value)
    for name, item in data.items():
        if isinstance(item, datetime):
            data[name] = item.isoformat()
    remember_request(session, key, fingerprint, data, utc_now())


def _audit(session: Session, actor: str, action: str, target: str) -> None:
    session.add(
        AuditRow(
            id=str(uuid7()),
            occurred_at=utc_now(),
            actor_id=actor,
            action=action,
            target_id=target,
            result="saved",
        )
    )


def _group_view(session: Session, row: IdentityLinkRow) -> IdentityLinkView:
    members = tuple(
        session.scalars(
            select(IdentityLinkMemberRow.node_id)
            .where(IdentityLinkMemberRow.group_id == row.id)
            .order_by(IdentityLinkMemberRow.node_id)
        )
    )
    return IdentityLinkView(
        row.id,
        row.revision,
        row.network_id,
        row.protocol,
        members,
        row.active,
        row.created_at,
        row.updated_at,
    )


class PostgresIdentityRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def candidates(
        self, node_id: str, search: str, after: str | None, limit: int
    ) -> IdentityCandidatePage:
        with workspace_session(self._database) as session:
            return read_candidates(session, node_id, search, after, limit)

    def key(self, node_id: str) -> IdentityKeyView:
        with self._database.session() as session:
            identity = session.get(NodeIdentityRow, node_id)
            if identity is None:
                raise NodeNotFound
            return key_view(identity, session.get(IdentityTrustRow, node_id))

    def pin_key(
        self, node_id: str, key: bytes, revision: int, actor: str, request_key: str
    ) -> IdentityKeyView:
        request = "identity.pin:" + selection_fingerprint([actor, request_key])
        fingerprint = selection_fingerprint([node_id, key.hex(), revision])
        with self._database.session() as session:
            prior = lookup_request(
                session, request, fingerprint, expire=release_request, clock=utc_now
            )
            if prior is not None:
                return _key_result(prior)
            identity = session.get(NodeIdentityRow, node_id, with_for_update=True)
            if identity is None:
                raise NodeNotFound
            if identity.protocol == "meshcore" and key.hex() != identity.native_key:
                raise SourceError("identity_native_key_mismatch", 409)
            row = session.get(IdentityTrustRow, node_id)
            if revision != (row.revision if row is not None else 0):
                raise SourceError("revision_conflict", 409)
            now = utc_now()
            state = pin_key(load_key_state(identity, row), key, now)
            row = save_key_state(
                session,
                identity,
                row,
                state,
                KeyEvidence(key, KeyTrust.OPERATOR_PINNED, now),
                "operator_pinned",
            )
            _audit(session, actor, "identity.key.pin", node_id)
            result = key_view(identity, row)
            _remember(session, request, fingerprint, result)
            return result

    def history(self, node_id: str, after: str | None, limit: int) -> IdentityHistoryPage:
        with self._database.session() as session:
            if session.get(NodeProjection, node_id) is None:
                raise NodeNotFound
            statement = select(IdentityHistoryRow).where(IdentityHistoryRow.node_id == node_id)
            if after is not None:
                statement = statement.where(IdentityHistoryRow.id > after)
            rows = list(session.scalars(statement.order_by(IdentityHistoryRow.id).limit(limit + 1)))
            page = rows[:limit]
            return IdentityHistoryPage(
                tuple(
                    IdentityHistoryEntry(
                        row.id,
                        node_id,
                        row.occurred_at,
                        row.action,
                        _encoded(row.public_key),
                        row.trust,
                        row.conflict,
                    )
                    for row in page
                ),
                page[-1].id if len(rows) > limit else None,
            )

    def links(
        self, node_id: str, after: str | None, limit: int, active: bool | None = None
    ) -> IdentityLinkPage:
        with self._database.session() as session:
            if session.get(NodeProjection, node_id) is None:
                raise NodeNotFound
            statement = (
                select(IdentityLinkRow)
                .join(IdentityLinkMemberRow, IdentityLinkMemberRow.group_id == IdentityLinkRow.id)
                .where(IdentityLinkMemberRow.node_id == node_id)
            )
            if after is not None:
                statement = statement.where(IdentityLinkRow.id > after)
            if active is not None:
                statement = statement.where(IdentityLinkRow.active.is_(active))
            rows = list(session.scalars(statement.order_by(IdentityLinkRow.id).limit(limit + 1)))
            page = rows[:limit]
            return IdentityLinkPage(
                tuple(_group_view(session, row) for row in page),
                page[-1].id if len(rows) > limit else None,
            )

    def link(self, members: tuple[str, ...], actor: str, request_key: str) -> IdentityLinkView:
        request = "identity.link:" + selection_fingerprint([actor, request_key])
        fingerprint = selection_fingerprint(sorted(members))
        with self._database.session() as session:
            prior = lookup_request(
                session, request, fingerprint, expire=release_request, clock=utc_now
            )
            if prior is not None:
                return _link_result(prior)
            nodes = list(
                session.scalars(
                    select(NodeProjection)
                    .where(NodeProjection.id.in_(members))
                    .order_by(NodeProjection.id)
                    .with_for_update()
                )
            )
            if len(nodes) != len(members):
                raise NodeNotFound
            validate_link_group(
                tuple(
                    LinkMember(node.id, node.network_id, Protocol(node.protocol)) for node in nodes
                )
            )
            overlapping = session.scalar(
                select(IdentityLinkMemberRow.node_id)
                .join(IdentityLinkRow, IdentityLinkMemberRow.group_id == IdentityLinkRow.id)
                .where(IdentityLinkMemberRow.node_id.in_(members), IdentityLinkRow.active.is_(True))
                .limit(1)
            )
            if overlapping is not None:
                raise SourceError("identity_already_linked", 409)
            now = utc_now()
            row = IdentityLinkRow(
                id=str(uuid7()),
                revision=1,
                network_id=nodes[0].network_id,
                protocol=nodes[0].protocol,
                active=True,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            for node in nodes:
                session.add(IdentityLinkMemberRow(group_id=row.id, node_id=node.id))
            session.flush()
            _audit(session, actor, "identity.link.create", row.id)
            result = _group_view(session, row)
            _remember(session, request, fingerprint, result)
            return result

    def unlink(
        self, group_id: str, revision: int, actor: str, request_key: str
    ) -> IdentityLinkView:
        request = "identity.unlink:" + selection_fingerprint([actor, request_key])
        fingerprint = selection_fingerprint([group_id, revision])
        with self._database.session() as session:
            prior = lookup_request(
                session, request, fingerprint, expire=release_request, clock=utc_now
            )
            if prior is not None:
                return _link_result(prior)
            row = session.get(IdentityLinkRow, group_id, with_for_update=True)
            if row is None:
                raise NodeNotFound
            if row.revision != revision:
                raise SourceError("revision_conflict", 409)
            if not row.active:
                raise SourceError("identity_link_inactive", 409)
            row.active, row.revision, row.updated_at = False, row.revision + 1, utc_now()
            _audit(session, actor, "identity.link.remove", group_id)
            result = _group_view(session, row)
            _remember(session, request, fingerprint, result)
            return result
