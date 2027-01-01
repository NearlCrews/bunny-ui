"""The newest BunnyUI, what changed, and the decision to skip it or not to look."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.api.virtual_nodes import Revision
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.updates import UpdateState
from bunnyui.services.updates import UpdateService
from fastapi import APIRouter, Depends, Request
from pydantic import Field


class UpdateSettingsInput(Input):
    revision: Revision
    check_enabled: bool
    # A version that gets no notice. A newer one gets one again.
    skipped_version: Annotated[str, Field(min_length=5, max_length=20)] | None


class UpdateStartInput(Input):
    # The version that the person saw. Another one is refused.
    version: Annotated[str, Field(min_length=5, max_length=20)]


def service(context: Context) -> UpdateService:
    if context.updates is None:
        raise AuthError("updates_unavailable", 503)
    return context.updates


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/updates")
    admin = Depends(context.require("admin"))

    @routes.get("", response_model=UpdateState | None, openapi_extra=policy("admin"))
    def state(principal: Annotated[Principal, admin]) -> UpdateState | None:
        """Return the newer releases, after asking GitHub if the last answer is old.

        The fixture mode has nothing to update, and returns null.
        """
        return service(context).state(principal)

    @routes.put("/settings", response_model=UpdateState, openapi_extra=mutation_policy("admin"))
    def save(
        value: UpdateSettingsInput, request: Request, principal: Annotated[Principal, admin]
    ) -> UpdateState:
        return service(context).save(
            principal,
            value.revision,
            value.check_enabled,
            value.skipped_version,
            idempotency_key(request),
        )

    @routes.post(
        "/start",
        status_code=202,
        response_model=UpdateState,
        openapi_extra=mutation_policy("admin"),
    )
    def start(
        value: UpdateStartInput, request: Request, principal: Annotated[Principal, admin]
    ) -> UpdateState:
        """Ask the helper on the host to run the command that updates this installation.

        This needs the browser of an administrator. An API key cannot do it.
        """
        return service(context).start(principal, value.version, idempotency_key(request))

    return routes
