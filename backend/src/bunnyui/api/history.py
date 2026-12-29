"""Storage policy and exact, dimension-aware summary API."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.history_queries import (
    SUMMARY_PARAMETERS,
    documented_parameters,
    page_request,
    summary_query,
)
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.history import SummaryPage
from bunnyui.domain.retention import StorageConfiguration, StoragePolicy, StorageStatus
from bunnyui.domain.rollups import RollupFamily
from bunnyui.services.history import HistoryService
from fastapi import APIRouter, Depends, Request
from pydantic import Field


class StoragePolicyInput(Input):
    revision: Annotated[int, Field(ge=1, lt=2**63)]
    limit_bytes: Annotated[int, Field(ge=1, lt=2**63)]
    minimum_free_bytes: Annotated[int, Field(ge=0, lt=2**63)]


def service(context: Context) -> HistoryService:
    if context.history is None:
        raise AuthError("history_service_unavailable", 503)
    return context.history


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    observe, admin = context.require("observe:read"), context.require("admin")

    @routes.get(
        "/storage/status", response_model=StorageStatus, openapi_extra=policy("observe:read")
    )
    def status(principal: Annotated[Principal, Depends(observe)]) -> StorageStatus:
        return service(context).status(principal)

    @routes.get(
        "/storage/policy", response_model=StorageConfiguration, openapi_extra=policy("admin")
    )
    def configuration(principal: Annotated[Principal, Depends(admin)]) -> StorageConfiguration:
        return service(context).policy(principal)

    @routes.patch(
        "/storage/policy",
        response_model=StorageConfiguration,
        openapi_extra=mutation_policy("admin"),
    )
    def save(
        body: StoragePolicyInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> StorageConfiguration:
        return service(context).save_policy(
            principal,
            StoragePolicy(body.limit_bytes, body.minimum_free_bytes),
            body.revision,
            idempotency_key(request),
        )

    @routes.get(
        "/statistics/{family}",
        response_model=SummaryPage,
        openapi_extra={
            **policy("observe:read"),
            "parameters": documented_parameters(
                SUMMARY_PARAMETERS, required=frozenset({"since", "until"})
            ),
        },
    )
    def summaries(
        family: RollupFamily, request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> SummaryPage:
        return service(context).summaries(
            principal, summary_query(request, family), page_request(request)
        )

    return routes
