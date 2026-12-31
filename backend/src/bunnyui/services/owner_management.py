"""Scope management reads and explicit local changes before entering storage."""

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.owner_management import (
    OWNER_PERMISSIONS,
    SETTING_ACTIONS,
    OwnerAction,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
    RadioSetting,
    SettingManagement,
    SettingPreview,
)
from bunnyui.ports.owner_management import OwnerRepository
from bunnyui.services.auth import actor_id


class OwnerService:
    def __init__(self, repository: OwnerRepository) -> None:
        self._repository = repository

    def management(self, principal: Principal, target: str) -> OwnerManagement:
        require_permissions(principal, "admin")
        return self._repository.management(target, actor_id(principal))

    def setting(
        self, principal: Principal, target: str, setting: RadioSetting
    ) -> SettingManagement:
        require_permissions(principal, "admin")
        return self._repository.setting(target, setting, actor_id(principal))

    def enrollment(
        self, principal: Principal, target: str, setting: RadioSetting
    ) -> OwnerEnrollment:
        require_permissions(principal, "admin")
        return self._repository.enrollment(target, setting)

    def set_enrollment(
        self,
        principal: Principal,
        key: str,
        target: str,
        revision: str,
        enabled: bool,
        setting: RadioSetting,
    ) -> OwnerEnrollment:
        require_permissions(principal, *OWNER_PERMISSIONS)
        return self._repository.set_enrollment(
            actor_id(principal), key, target, revision, enabled, setting
        )

    def preview(
        self, principal: Principal, target: str, source: str, revision: str, name: str
    ) -> OwnerPreview:
        """Preview a name, in the shape that version 0.1.4 introduced."""
        seen = self.preview_setting(principal, target, "name", source, revision, name)
        return OwnerPreview(target, source, revision, str(seen.before), str(seen.after))

    def preview_setting(
        self,
        principal: Principal,
        target: str,
        setting: RadioSetting,
        source: str,
        revision: str,
        value: str | int,
    ) -> SettingPreview:
        require_permissions(principal, "admin")
        return self._repository.preview(target, setting, source, revision, value)

    def read_setting(
        self, principal: Principal, key: str, target: str, setting: RadioSetting, source: str
    ) -> OwnerOperation:
        return self.submit(principal, key, target, source, SETTING_ACTIONS[setting][0])

    def change_setting(
        self,
        principal: Principal,
        key: str,
        target: str,
        setting: RadioSetting,
        source: str,
        revision: str,
        value: str | int,
        confirmed: str | None = None,
    ) -> OwnerOperation:
        action = SETTING_ACTIONS[setting][1]
        return self.submit(principal, key, target, source, action, revision, value, confirmed)

    def submit(
        self,
        principal: Principal,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None = None,
        value: str | int | None = None,
        confirmed: str | None = None,
    ) -> OwnerOperation:
        require_permissions(principal, *OWNER_PERMISSIONS)
        return self._repository.submit(
            actor_id(principal), key, target, source, action, revision, value, confirmed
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
