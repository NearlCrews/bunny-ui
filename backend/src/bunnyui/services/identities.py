"""Permission and input boundaries for reviewed keys and reversible identity groups."""

import base64
import binascii
from uuid import UUID

from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.identity_views import (
    IdentityCandidatePage,
    IdentityHistoryPage,
    IdentityKeyView,
    IdentityLinkPage,
    IdentityLinkView,
)
from bunnyui.domain.sources import identifier
from bunnyui.ports.identities import IdentityRepository
from bunnyui.services.auth import actor_id


def _require(principal: Principal, permission: str) -> None:
    if permission not in principal.permissions:
        raise AuthError("permission_denied", 403)


def _revision(value: int) -> None:
    if type(value) is not int or not 0 <= value < 2**63:
        raise AuthError("invalid_revision", 422)


def _page(after: str | None, limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise AuthError("invalid_request", 422)
    if after is not None:
        try:
            if str(UUID(after)) != after:
                raise ValueError
        except ValueError:
            raise AuthError("invalid_page_cursor", 422) from None


class IdentityService:
    def __init__(self, repository: IdentityRepository) -> None:
        self._repository = repository

    def candidates(
        self,
        principal: Principal,
        node_id: str,
        search: str = "",
        after: str | None = None,
        limit: int = 50,
    ) -> IdentityCandidatePage:
        _require(principal, "observe:read")
        identifier(node_id)
        if after is not None:
            identifier(after)
        if type(limit) is not int or not 1 <= limit <= 100 or len(search) > 120 or "\x00" in search:
            raise AuthError("invalid_request", 422)
        return self._repository.candidates(node_id, search, after, limit)

    def key(self, principal: Principal, node_id: str) -> IdentityKeyView:
        _require(principal, "observe:read")
        identifier(node_id)
        return self._repository.key(node_id)

    def pin_key(
        self, principal: Principal, node_id: str, encoded: str, revision: int, request_key: str
    ) -> IdentityKeyView:
        _require(principal, "admin")
        identifier(node_id)
        _revision(revision)
        try:
            key = base64.b64decode(encoded, validate=True)
        except ValueError, binascii.Error:
            raise AuthError("invalid_public_key", 422) from None
        if len(key) != 32 or base64.b64encode(key).decode() != encoded:
            raise AuthError("invalid_public_key", 422)
        return self._repository.pin_key(node_id, key, revision, actor_id(principal), request_key)

    def history(
        self, principal: Principal, node_id: str, after: str | None = None, limit: int = 50
    ) -> IdentityHistoryPage:
        _require(principal, "observe:read")
        identifier(node_id)
        _page(after, limit)
        return self._repository.history(node_id, after, limit)

    def links(
        self,
        principal: Principal,
        node_id: str,
        after: str | None = None,
        limit: int = 50,
        active: bool | None = None,
    ) -> IdentityLinkPage:
        _require(principal, "observe:read")
        identifier(node_id)
        _page(after, limit)
        return self._repository.links(node_id, after, limit, active)

    def link(
        self, principal: Principal, members: tuple[str, ...], request_key: str
    ) -> IdentityLinkView:
        _require(principal, "admin")
        if not 2 <= len(members) <= 32 or len(set(members)) != len(members):
            raise AuthError("invalid_identity_link", 422)
        for node_id in members:
            identifier(node_id)
        return self._repository.link(tuple(sorted(members)), actor_id(principal), request_key)

    def unlink(
        self, principal: Principal, group_id: str, revision: int, request_key: str
    ) -> IdentityLinkView:
        _require(principal, "admin")
        _page(group_id, 1)
        _revision(revision)
        return self._repository.unlink(group_id, revision, actor_id(principal), request_key)
