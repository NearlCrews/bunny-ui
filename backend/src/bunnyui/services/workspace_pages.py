"""Authorized traversal of complete bounded observation lists."""

from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.pages import Page, PageRequest
from bunnyui.domain.workspace import DetailKind, DetailRow, SourceOption, WorkspaceQuery
from bunnyui.ports.workspace_pages import WorkspacePageRepository


class WorkspacePageService:
    def __init__(self, repository: WorkspacePageRepository) -> None:
        self._repository = repository

    @staticmethod
    def _require(principal: Principal) -> None:
        if "observe:read" not in principal.permissions:
            raise AuthError("permission_denied", 403)

    def details(
        self,
        principal: Principal,
        kind: DetailKind,
        query: WorkspaceQuery,
        page: PageRequest,
        subject: str | None = None,
    ) -> Page[DetailRow]:
        self._require(principal)
        return self._repository.details(kind, query, page, subject)

    def sources(self, principal: Principal, page: PageRequest) -> Page[SourceOption]:
        self._require(principal)
        return self._repository.sources(page)

    def networks(self, principal: Principal, page: PageRequest) -> Page[str]:
        self._require(principal)
        return self._repository.networks(page)
