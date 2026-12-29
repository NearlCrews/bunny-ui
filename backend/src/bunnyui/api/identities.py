"""Scoped identity review and reversible linking HTTP contracts."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.history_queries import parameters
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.identity_views import (
    IdentityCandidatePage,
    IdentityHistoryPage,
    IdentityKeyView,
    IdentityLinkPage,
    IdentityLinkView,
)
from bunnyui.services.identities import IdentityService
from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field


class IdentityKeyInput(Input):
    revision: Annotated[int, Field(ge=0, lt=2**63)]
    public_key: Annotated[str, Field(min_length=44, max_length=44)]


class IdentityLinkInput(Input):
    members: Annotated[list[str], Field(min_length=2, max_length=32)]


class IdentityUnlinkInput(Input):
    revision: Annotated[int, Field(ge=1, lt=2**63)]


def service(context: Context) -> IdentityService:
    if context.identities is None:
        raise AuthError("identity_service_unavailable", 503)
    return context.identities


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    observe, admin = context.require("observe:read"), context.require("admin")

    @routes.get(
        "/nodes/{node_id}/identity/link-candidates",
        response_model=IdentityCandidatePage,
        openapi_extra=policy("observe:read"),
    )
    def candidates(
        node_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(observe)],
        search: Annotated[str, Query(max_length=120)] = "",
        after: Annotated[str | None, Query(max_length=120)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> IdentityCandidatePage:
        parameters(request, frozenset({"search", "after", "limit"}))
        return service(context).candidates(principal, node_id, search, after, limit)

    @routes.get(
        "/nodes/{node_id}/identity",
        response_model=IdentityKeyView,
        openapi_extra=policy("observe:read"),
    )
    def key(node_id: str, principal: Annotated[Principal, Depends(observe)]) -> IdentityKeyView:
        return service(context).key(principal, node_id)

    @routes.put(
        "/nodes/{node_id}/identity",
        response_model=IdentityKeyView,
        openapi_extra=mutation_policy("admin"),
    )
    def pin(
        node_id: str,
        value: IdentityKeyInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> IdentityKeyView:
        return service(context).pin_key(
            principal, node_id, value.public_key, value.revision, idempotency_key(request)
        )

    @routes.get(
        "/nodes/{node_id}/identity/history",
        response_model=IdentityHistoryPage,
        openapi_extra=policy("observe:read"),
    )
    def history(
        node_id: str,
        principal: Annotated[Principal, Depends(observe)],
        after: Annotated[str | None, Query(max_length=36)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> IdentityHistoryPage:
        return service(context).history(principal, node_id, after, limit)

    @routes.get(
        "/nodes/{node_id}/identity/links",
        response_model=IdentityLinkPage,
        openapi_extra=policy("observe:read"),
    )
    def links(
        node_id: str,
        principal: Annotated[Principal, Depends(observe)],
        after: Annotated[str | None, Query(max_length=36)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        active: bool | None = None,
    ) -> IdentityLinkPage:
        return service(context).links(principal, node_id, after, limit, active)

    @routes.post(
        "/identity-links",
        response_model=IdentityLinkView,
        status_code=201,
        openapi_extra=mutation_policy("admin"),
    )
    def link(
        value: IdentityLinkInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> IdentityLinkView:
        return service(context).link(principal, tuple(value.members), idempotency_key(request))

    @routes.post(
        "/identity-links/{group_id}/unlink",
        response_model=IdentityLinkView,
        openapi_extra=mutation_policy("admin"),
    )
    def unlink(
        group_id: str,
        value: IdentityUnlinkInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> IdentityLinkView:
        return service(context).unlink(
            principal, group_id, value.revision, idempotency_key(request)
        )

    return routes
