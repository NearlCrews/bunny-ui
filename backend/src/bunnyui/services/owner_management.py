"""Scope management reads and explicit local changes before entering storage."""

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.owner_management import (
    OWNER_PERMISSIONS,
    OwnerAction,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
)
from bunnyui.ports.owner_management import OwnerRepository
from bunnyui.services.auth import actor_id


class OwnerService:
    def __init__(self, repository: OwnerRepository) -> None:
        self._repository = repository

    def management(self, principal: Principal, target: str) -> OwnerManagement:
        require_permissions(principal, "admin")
        return self._repository.management(target, actor_id(principal))

    def enrollment(self, principal: Principal, target: str) -> OwnerEnrollment:
        require_permissions(principal, "admin")
        return self._repository.enrollment(target)

    def set_enrollment(
        self, principal: Principal, key: str, target: str, revision: str, enabled: bool
    ) -> OwnerEnrollment:
        require_permissions(principal, *OWNER_PERMISSIONS)
        return self._repository.set_enrollment(actor_id(principal), key, target, revision, enabled)

    def preview(
        self, principal: Principal, target: str, source: str, revision: str, name: str
    ) -> OwnerPreview:
        require_permissions(principal, "admin")
        return self._repository.preview(target, source, revision, name)

    def submit(
        self,
        principal: Principal,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None = None,
        name: str | None = None,
    ) -> OwnerOperation:
        require_permissions(principal, *OWNER_PERMISSIONS)
        return self._repository.submit(
            actor_id(principal), key, target, source, action, revision, name
        )

    def receipt(self, principal: Principal, id: str) -> OwnerOperation:
        require_permissions(principal, "admin")
        return self._repository.receipt(actor_id(principal), id)

    def by_key(self, principal: Principal, target: str, key: str) -> OwnerOperation:
        require_permissions(principal, "admin")
        return self._repository.by_key(actor_id(principal), target, key)

    def cancel(self, principal: Principal, id: str, key: str) -> OwnerOperation:
        require_permissions(principal, *OWNER_PERMISSIONS)
        return self._repository.cancel(actor_id(principal), id, key)
