"""Both fleet reads return stored, observer-visible facts."""

from typing import Annotated

from bunnyui.api.context import Context, policy
from bunnyui.api.history_queries import (
    PAGE_PARAMETERS,
    documented_parameters,
    page_request,
    parameters,
)
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.fleet import Attachment, FleetFilters, FleetRadio
from bunnyui.domain.pages import MAX_PAGE_SIZE, Page
from bunnyui.domain.workspace import ProtocolName
from bunnyui.services.fleet import FleetService
from fastapi import APIRouter, Depends, Query, Request


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/fleet")
    observe = context.require("observe:read")
    access = policy("observe:read")
    paging = documented_parameters(PAGE_PARAMETERS)
    for field in paging:
        if field["name"] == "limit":
            field["schema"] = {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_PAGE_SIZE,
                "default": 25,
            }

    def service() -> FleetService:
        if context.fleet is None:
            raise AuthError("history_service_unavailable", 503)
        return context.fleet

    @routes.get("", response_model=Page[FleetRadio], openapi_extra={**access, "parameters": paging})
    def fleet(
        request: Request,
        principal: Annotated[Principal, Depends(observe)],
        search: Annotated[str, Query(max_length=120)] = "",
        protocol: ProtocolName | None = None,
        network: Annotated[str | None, Query(max_length=120)] = None,
        attachment: Attachment | None = None,
    ) -> Page[FleetRadio]:
        parameters(request, PAGE_PARAMETERS | {"search", "protocol", "network", "attachment"})
        page = page_request(request, default=25)
        return service().fleet(principal, FleetFilters(search, protocol, network, attachment), page)

    @routes.get("/{id}", response_model=FleetRadio, openapi_extra=access)
    def radio(
        id: str, request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> FleetRadio:
        parameters(request, frozenset())
        return service().radio(principal, id)

    return routes
