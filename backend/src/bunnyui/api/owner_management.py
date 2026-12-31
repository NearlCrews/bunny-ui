"""Actor-bound management receipts and deliberate reads of one locally owned radio."""

from typing import Annotated
from uuid import UUID

from bunnyui.api.context import Context, idempotency_key, permissions_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.display_timeouts import ALWAYS_ON
from bunnyui.domain.owner_management import (
    OWNER_PERMISSIONS,
    DisplayManagement,
    DisplayPreview,
    OwnerEnrollment,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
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
    long_name: Annotated[str, Field(min_length=1, max_length=24)]


class DisplayEditInput(OwnerReadInput):
    revision: Annotated[str, Field(min_length=1, max_length=128)]
    seconds: Annotated[
        int,
        Field(
            ge=0,
            le=ALWAYS_ON,
            strict=True,
            description=(
                "Seconds until the display turns off, up to 2147483. Zero asks for the "
                "firmware's default, and 4294967295 is the protocol's value for always on."
            ),
        ),
    ]


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    base = "/nodes/{id}/management"
    display = base + "/display"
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

    @routes.get(display, response_model=DisplayManagement, openapi_extra=protected)
    def display_management(
        id: str, principal: Annotated[Principal, Depends(admin)]
    ) -> DisplayManagement:
        return service().display(principal, id)

    @routes.get(display + "/enrollment", response_model=OwnerEnrollment, openapi_extra=protected)
    def display_enrollment(
        id: str, principal: Annotated[Principal, Depends(admin)]
    ) -> OwnerEnrollment:
        return service().enrollment(principal, id, "display")

    @routes.put(display + "/enrollment", response_model=OwnerEnrollment, openapi_extra=mutation)
    def set_display_enrollment(
        id: str,
        value: OwnerEnrollmentInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerEnrollment:
        return service().set_enrollment(
            principal, idempotency_key(request), id, value.revision, value.enabled, "display"
        )

    @routes.post(display + "/previews", response_model=DisplayPreview, openapi_extra=protected)
    def preview_display(
        id: str, value: DisplayEditInput, principal: Annotated[Principal, Depends(admin)]
    ) -> DisplayPreview:
        return service().preview_display(
            principal, id, value.source_id, value.revision, value.seconds
        )

    @routes.post(
        display + "/reads", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def read_display(
        id: str,
        value: OwnerReadInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().submit(
            principal, idempotency_key(request), id, value.source_id, "display_read"
        )

    @routes.post(
        display + "/changes", status_code=202, response_model=OwnerOperation, openapi_extra=mutation
    )
    def change_display(
        id: str,
        value: DisplayEditInput,
        request: Request,
        principal: Annotated[Principal, Depends(operate)],
    ) -> OwnerOperation:
        return service().submit(
            principal,
            idempotency_key(request),
            id,
            value.source_id,
            "display_change",
            value.revision,
            value.seconds,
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
