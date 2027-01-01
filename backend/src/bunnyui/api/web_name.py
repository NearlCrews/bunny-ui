"""The name of the web page in a private Tailscale network."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.api.virtual_nodes import Revision
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.publications import MAX_LABEL
from bunnyui.domain.web_name import WebName
from bunnyui.services.web_name import WebNameService
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field


class WebNameInput(Input):
    revision: Revision
    label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)]
    # Ask Tailscale for a link. Without it, only the name changes.
    sign_in: bool


def service(context: Context) -> WebNameService:
    if context.web_name is None:
        raise AuthError("web_name_unavailable", 503)
    return context.web_name


def router(context: Context) -> APIRouter:
    """Every route needs the browser of an administrator. An API key gets no link."""
    routes = APIRouter(prefix="/api/v1/web-name")
    admin = Depends(context.require("admin"))

    @routes.get("", response_model=WebName, openapi_extra=policy("admin"))
    def web_name(principal: Annotated[Principal, admin], response: Response) -> WebName:
        # The link adds BunnyUI to the network of whoever opens it.
        response.headers["Cache-Control"] = "no-store"
        return service(context).web_name(principal)

    @routes.put("", response_model=WebName, openapi_extra=mutation_policy("admin"))
    def save_web_name(
        value: WebNameInput, request: Request, principal: Annotated[Principal, admin]
    ) -> WebName:
        return service(context).save(
            principal, value.revision, value.label, value.sign_in, idempotency_key(request)
        )

    @routes.delete("", response_model=WebName, openapi_extra=mutation_policy("admin"))
    def remove_web_name(
        request: Request,
        principal: Annotated[Principal, admin],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
    ) -> WebName:
        """Sign BunnyUI out of Tailscale. A person deletes the old entry there."""
        return service(context).remove(principal, revision, idempotency_key(request))

    @routes.get(
        "/qr",
        response_class=Response,
        responses={200: {"content": {"image/svg+xml": {"schema": {"type": "string"}}}}},
        openapi_extra=policy("admin"),
    )
    def qr_code(principal: Annotated[Principal, admin]) -> Response:
        return Response(
            service(context).qr_code(principal),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    return routes
