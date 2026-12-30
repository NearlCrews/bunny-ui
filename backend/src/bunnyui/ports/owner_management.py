"""The private local owner-name queue and safe read models."""

from typing import Protocol

from bunnyui.domain.owner_management import (
    OwnerAction,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
)


class OwnerRepository(Protocol):
    def management(self, target: str, actor: str) -> OwnerManagement: ...
    def enrollment(self, target: str) -> OwnerEnrollment: ...
    def set_enrollment(
        self, actor: str, key: str, target: str, revision: str, enabled: bool
    ) -> OwnerEnrollment: ...
    def preview(self, target: str, source: str, revision: str, name: str) -> OwnerPreview: ...
    def submit(
        self,
        actor: str,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None,
        name: str | None,
    ) -> OwnerOperation: ...
    def receipt(self, actor: str, id: str) -> OwnerOperation: ...
    def by_key(self, actor: str, target: str, key: str) -> OwnerOperation: ...
    def cancel(self, actor: str, id: str, key: str) -> OwnerOperation: ...
