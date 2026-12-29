"""Complete keyset lists for details omitted from the compact visual workspace."""

from typing import Annotated

from bunnyui.api.context import Context, policy
from bunnyui.api.history_queries import (
    DETAIL_PARAMETERS,
    PAGE_PARAMETERS,
    documented_parameters,
    page_request,
    parameters,
    workspace_query,
)
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.pages import Page
from bunnyui.domain.workspace import DetailKind, DetailRow, SourceOption
from bunnyui.services.workspace_pages import WorkspacePageService
from fastapi import APIRouter, Depends, Request


def service(context: Context) -> WorkspacePageService:
    if context.workspace_pages is None:
        raise AuthError("history_service_unavailable", 503)
    return context.workspace_pages


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/workspace")
    observe = context.require("observe:read")
    # A selector catalog is complete, so its routes accept no workspace filter.
    catalog = {**policy("observe:read"), "parameters": documented_parameters(PAGE_PARAMETERS)}
    detail = {**policy("observe:read"), "parameters": documented_parameters(DETAIL_PARAMETERS)}

    @routes.get("/sources", response_model=Page[SourceOption], openapi_extra=catalog)
    def sources(
        request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> Page[SourceOption]:
        parameters(request, PAGE_PARAMETERS)
        return service(context).sources(principal, page_request(request))

    @routes.get("/networks", response_model=Page[str], openapi_extra=catalog)
    def networks(request: Request, principal: Annotated[Principal, Depends(observe)]) -> Page[str]:
        parameters(request, PAGE_PARAMETERS)
        return service(context).networks(principal, page_request(request))

    @routes.get(
        "/traffic/{packet}/receptions", response_model=Page[DetailRow], openapi_extra=detail
    )
    def receptions(
        packet: str, request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> Page[DetailRow]:
        return service(context).details(
            principal, "receptions", workspace_query(request), page_request(request), packet
        )

    @routes.get("/{kind}", response_model=Page[DetailRow], openapi_extra=detail)
    def details(
        kind: DetailKind, request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> Page[DetailRow]:
        if kind == "receptions":
            raise AuthError("not_found", 404)
        return service(context).details(
            principal, kind, workspace_query(request), page_request(request)
        )

    return routes
