"""Bounded observation detail and selector catalogs, independent of persistence."""

from typing import Protocol

from bunnyui.domain.pages import Page, PageRequest
from bunnyui.domain.workspace import (
    DetailKind,
    DetailRow,
    SourceOption,
    WorkspaceQuery,
)


class WorkspacePageRepository(Protocol):
    def details(
        self, kind: DetailKind, query: WorkspaceQuery, page: PageRequest, subject: str | None = None
    ) -> Page[DetailRow]: ...

    def sources(self, page: PageRequest) -> Page[SourceOption]: ...

    def networks(self, page: PageRequest) -> Page[str]: ...
