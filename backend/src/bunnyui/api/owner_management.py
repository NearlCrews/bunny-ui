"""Actor-bound management receipts and deliberate reads of one radio's settings.

The routes without a setting address the name. Version 0.1.4 introduced them, so its clients
keep working. Every other route takes any setting.
"""

from typing import Annotated
from uuid import UUID

from bunnyui.api.context import Context, idempotency_key, permissions_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.owner_management import (
    OWNER_PERMISSIONS,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
    RadioSetting,
    SettingManagement,
    SettingPreview,
)
from bunnyui.services.owner_management import OwnerService
from fastapi import APIRouter, Depends, Request
from pydantic import Field


class OwnerReadInput(Input):
    source_id: Annotated[str, Field(min_length=1, max_length=120)]


class OwnerEnrollmentInput(Input):
    revision: Annotated[str, Field(min_length=1, max_length=128)]
    enabled: bool


class OwnerEditInput(OwnerReadInput):
    revision: Annotated[str, Field(min_length=1, max_length=128)]
    long_name: Annotated[str, Field(min_length=1, max_length=31)]


class SettingEditInput(OwnerReadInput):
    revision: Annotated[str, Field(min_length=1, max_length=128)]
    value: (
        # The setting itself says which text its radio accepts.
        Annotated[str, Field(max_length=256, strict=True)]
        | Annotated[int, Field(ge=0, le=0xFFFFFFFF, strict=True)]
    )


class SettingChangeInput(SettingEditInput):
    # The text that the form of the setting asks for. Most settings ask for none.
    confirmation: Annotated[str, Field(max_length=32)] | None = None


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    base = "/nodes/{id}/management"
    each = base + "/settings/{setting}"
    ops = "/management/operations/{id}"
    admin = context.require("admin")
    operate = context.require_all(OWNER_PERMISSIONS)
    protected = policy("admin")
    mutation = permissions_policy(OWNER_PERMISSIONS)

    def service() -> OwnerService:
        if context.owner_management is None:
            raise AuthError("owner_service_unavailable", 503)
        return context.owner_management

    @routes.get(base, response_model=OwnerManagement, openapi_extra=protected)
    def owner_management(
        id: str, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerManagement:
        return service().management(principal, id)

    @routes.get(base + "/enrollment", response_model=OwnerEnrollment, openapi_extra=protected)
    def owner_enrollment(
        id: str, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerEnrollment:
        return service().enrollment(principal, id, "name")

    @routes.put(base + "/enrollment", response_model=OwnerEnrollment, openapi_extra=mutation)
    def set_owner_enrollment(
        id: str,
        value: OwnerEnrollmentInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerEnrollment:
        return service().set_enrollment(
            principal, idempotency_key(request), id, value.revision, value.enabled, "name"
        )

    @routes.post(base + "/previews", response_model=OwnerPreview, openapi_extra=protected)
    def preview_owner(
        id: str, value: OwnerEditInput, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerPreview:
        return service().preview(principal, id, value.source_id, value.revision, value.long_name)

    @routes.post(
        base + "/reads", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def read_owner(
        id: str,
        value: OwnerReadInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().submit(principal, idempotency_key(request), id, value.source_id, "read")

    @routes.post(
        base + "/changes", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def change_owner(
        id: str,
        value: OwnerEditInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().submit(
            principal,
            idempotency_key(request),
            id,
            value.source_id,
            "rename",
            value.revision,
            value.long_name,
        )

    @routes.get(each, response_model=SettingManagement, openapi_extra=protected)
    def setting_management(
        id: str, setting: RadioSetting, principal: Annotated[Principal, Depends(admin)]
    ) -> SettingManagement:
        return service().setting(principal, id, setting)

    @routes.get(each + "/enrollment", response_model=OwnerEnrollment, openapi_extra=protected)
    def setting_enrollment(
        id: str, setting: RadioSetting, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerEnrollment:
        return service().enrollment(principal, id, setting)

    @routes.put(each + "/enrollment", response_model=OwnerEnrollment, openapi_extra=mutation)
    def set_setting_enrollment(
        id: str,
        setting: RadioSetting,
        value: OwnerEnrollmentInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerEnrollment:
        return service().set_enrollment(
            principal, idempotency_key(request), id, value.revision, value.enabled, setting
        )

    @routes.post(each + "/previews", response_model=SettingPreview, openapi_extra=protected)
    def preview_setting(
        id: str,
        setting: RadioSetting,
        value: SettingEditInput,
        principal: Annotated[Principal, Depends(admin)],
    ) -> SettingPreview:
        return service().preview_setting(
            principal, id, setting, value.source_id, value.revision, value.value
        )

    @routes.post(
        each + "/reads", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def read_setting(
        id: str,
        setting: RadioSetting,
        value: OwnerReadInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().read_setting(
            principal, idempotency_key(request), id, setting, value.source_id
        )

    @routes.post(
        each + "/changes", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def change_setting(
        id: str,
        setting: RadioSetting,
        value: SettingChangeInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().change_setting(
            principal,
            idempotency_key(request),
            id,
            setting,
            value.source_id,
            value.revision,
            value.value,
            value.confirmation,
        )

    @routes.get(
        base + "/operations/by-key/{key}", response_model=OwnerOperation, openapi_extra=protected
    )
    def owner_by_key(
        id: str, key: UUID, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerOperation:
        return service().by_key(principal, id, str(key))

    @routes.get(ops, response_model=OwnerOperation, openapi_extra=protected)
    def owner_operation(id: str, principal: Annotated[Principal, Depends(admin)]) -> OwnerOperation:
        return service().receipt(principal, id)

    @routes.post(ops + "/cancel", response_model=OwnerOperation, openapi_extra=mutation)
    def cancel_owner(
        id: str, request: Request, principal: Annotated[Principal, Depends(operate)]
    ) -> OwnerOperation:
        return service().cancel(principal, id, idempotency_key(request))

    return routes
