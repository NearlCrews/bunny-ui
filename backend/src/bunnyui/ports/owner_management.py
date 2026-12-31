"""The private local settings queue and safe read models."""

from typing import Protocol

from bunnyui.domain.owner_management import (
    OwnerAction,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    RadioSetting,
    SettingManagement,
    SettingPreview,
)


class OwnerRepository(Protocol):
    def management(self, target: str, actor: str) -> OwnerManagement: ...
    def setting(self, target: str, setting: RadioSetting, actor: str) -> SettingManagement: ...
    def enrollment(self, target: str, setting: RadioSetting) -> OwnerEnrollment: ...
    def set_enrollment(
        self,
        actor: str,
        key: str,
        target: str,
        revision: str,
        enabled: bool,
        setting: RadioSetting,
    ) -> OwnerEnrollment: ...
    def preview(
        self, target: str, setting: RadioSetting, source: str, revision: str, value: str | int
    ) -> SettingPreview: ...
    def submit(
        self,
        actor: str,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None,
        value: str | int | None,
        confirmed: str | None,
    ) -> OwnerOperation: ...
    def receipt(self, actor: str, id: str) -> OwnerOperation: ...
    def by_key(self, actor: str, target: str, key: str) -> OwnerOperation: ...
    def cancel(self, actor: str, id: str, key: str) -> OwnerOperation: ...
