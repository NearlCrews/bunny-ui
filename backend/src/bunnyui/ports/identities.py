"""Reviewed identities and explicit linking are independent persistence operations."""

from typing import Protocol

from bunnyui.domain.identity_views import (
    IdentityCandidatePage,
    IdentityHistoryPage,
    IdentityKeyView,
    IdentityLinkPage,
    IdentityLinkView,
)


class IdentityRepository(Protocol):
    def candidates(
        self, node_id: str, search: str, after: str | None, limit: int
    ) -> IdentityCandidatePage: ...

    def key(self, node_id: str) -> IdentityKeyView: ...

    def pin_key(
        self, node_id: str, key: bytes, revision: int, actor: str, request_key: str
    ) -> IdentityKeyView: ...

    def history(self, node_id: str, after: str | None, limit: int) -> IdentityHistoryPage: ...

    def links(
        self, node_id: str, after: str | None, limit: int, active: bool | None = None
    ) -> IdentityLinkPage: ...

    def link(self, members: tuple[str, ...], actor: str, request_key: str) -> IdentityLinkView: ...

    def unlink(
        self, group_id: str, revision: int, actor: str, request_key: str
    ) -> IdentityLinkView: ...
