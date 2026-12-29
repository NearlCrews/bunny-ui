"""Jobs that decode stored packets with a channel key that was added later."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, permissions_policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.decoding import DecodingJob, DecodingJobs
from bunnyui.services.decoding import PERMISSIONS, DecodingService
from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, Field

# JSON times remain strings at the HTTP boundary, including in strict mode.
Time = Annotated[AwareDatetime, Field(strict=False)]


class DecodingInput(Input):
    channel_id: Annotated[str, Field(min_length=1, max_length=120)]
    since: Time
    until: Time


def service(context: Context) -> DecodingService:
    if context.decoding is None:
        raise AuthError("message_service_unavailable", 503)
    return context.decoding


def router(context: Context) -> APIRouter:
    routes = APIRouter(
        prefix="/api/v1/decoding-jobs", dependencies=[Depends(context.require("messages:read"))]
    )
    admin = context.require("admin")
    needs = permissions_policy(PERMISSIONS, retried=False)

    @routes.get("", response_model=DecodingJobs, openapi_extra=needs)
    def jobs(principal: Annotated[Principal, Depends(admin)]) -> DecodingJobs:
        return service(context).jobs(principal)

    @routes.post(
        "",
        response_model=DecodingJob,
        status_code=202,
        openapi_extra=permissions_policy(PERMISSIONS),
    )
    def start(
        value: DecodingInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> DecodingJob:
        return service(context).start(
            principal, value.channel_id, value.since, value.until, idempotency_key(request)
        )

    @routes.post("/{job_id}/stop", response_model=DecodingJob, openapi_extra=needs)
    def stop(job_id: str, principal: Annotated[Principal, Depends(admin)]) -> DecodingJob:
        return service(context).stop(principal, job_id)

    @routes.post("/{job_id}/continue", response_model=DecodingJob, openapi_extra=needs)
    def resume(job_id: str, principal: Annotated[Principal, Depends(admin)]) -> DecodingJob:
        return service(context).resume(principal, job_id)

    return routes
