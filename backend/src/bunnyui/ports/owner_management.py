"""The private local settings queue and safe read models."""

from typing import Protocol

from bunnyui.domain.owner_management import (
    DisplayManagement,
    DisplayPreview,
    OwnerAction,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
    RadioSetting,
)


class OwnerRepository(Protocol):
    def management(self, target: str, actor: str) -> OwnerManagement: ...
    def display(self, target: str, actor: str) -> DisplayManagement: ...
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
    def preview(self, target: str, source: str, revision: str, name: str) -> OwnerPreview: ...
    def preview_display(
        self, target: str, source: str, revision: str, seconds: int
    ) -> DisplayPreview: ...
    def submit(
        self,
        actor: str,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None,
        value: str | int | None,
    ) -> OwnerOperation: ...
    def receipt(self, actor: str, id: str) -> OwnerOperation: ...
    def by_key(self, actor: str, target: str, key: str) -> OwnerOperation: ...
    def cancel(self, actor: str, id: str, key: str) -> OwnerOperation: ...
