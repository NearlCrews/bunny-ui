"""Names on the tailnet for virtual nodes, and the stored key that adds them."""

from typing import Annotated, Any

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.api.virtual_nodes import Revision
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.publications import MAX_ACCESS_KEY, MAX_LABEL, AccessKey, Publication
from bunnyui.services.publications import PublicationService
from bunnyui.services.virtual_nodes import CHANGE_PERMISSIONS, ENABLE_PERMISSIONS
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field, SecretStr


class PublicationInput(Input):
    virtual_node_id: Annotated[str, Field(min_length=1, max_length=80)]
    label: Annotated[str | None, Field(min_length=1, max_length=MAX_LABEL)] = None
    # Instead of a label: use the name of the web page, for the devices of this account.
    web_account: Annotated[str | None, Field(min_length=1, max_length=255)] = None
    replaces_id: Annotated[str | None, Field(min_length=1, max_length=36)] = None


class PublicationSaveInput(Input):
    revision: Revision
    wanted: bool
    accept_binding: bool = False


class AccessKeyInput(Input):
    revision: Revision
    key: Annotated[SecretStr, Field(min_length=1, max_length=MAX_ACCESS_KEY)]


def service(context: Context) -> PublicationService:
    if context.publications is None:
        raise AuthError("publication_service_unavailable", 503)
    return context.publications


def _changes(*conditional: str) -> dict[str, Any]:
    return {
        **mutation_policy("admin"),
        "x-required-permissions": list(CHANGE_PERMISSIONS),
        **({"x-conditional-permissions": list(conditional)} if conditional else {}),
    }


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    observe, admin = context.require("observe:read"), context.require("admin")
    command = [Depends(context.require("radio:command"))]

    @routes.get(
        "/publications",
        response_model=list[Publication],
        openapi_extra=policy("observe:read"),
    )
    def publications(
        principal: Annotated[Principal, Depends(observe)],
    ) -> tuple[Publication, ...]:
        return service(context).publications(principal)

    @routes.post(
        "/publications",
        response_model=Publication,
        status_code=201,
        dependencies=command,
        openapi_extra=_changes(*ENABLE_PERMISSIONS),
    )
    def create_publication(
        value: PublicationInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Publication:
        return service(context).create(
            principal,
            value.virtual_node_id,
            value.label,
            value.replaces_id,
            idempotency_key(request),
            value.web_account,
        )

    @routes.put(
        "/publications/{publication_id}",
        response_model=Publication,
        dependencies=command,
        openapi_extra=_changes(*ENABLE_PERMISSIONS),
    )
    def save_publication(
        publication_id: str,
        value: PublicationSaveInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Publication:
        return service(context).save(
            principal,
            publication_id,
            value.revision,
            value.wanted,
            value.accept_binding,
            idempotency_key(request),
        )

    @routes.delete(
        "/publications/{publication_id}",
        status_code=204,
        dependencies=command,
        openapi_extra=_changes(),
    )
    def retire_publication(
        publication_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
        accept_unproven: Annotated[bool, Query()] = False,
    ) -> Response:
        """Start the removal. The list shows the name until its apps and its device are gone."""
        service(context).retire(
            principal, publication_id, revision, accept_unproven, idempotency_key(request)
        )
        return Response(status_code=204)

    @routes.get(
        "/integrations/tailscale",
        response_model=AccessKey,
        openapi_extra=policy("admin"),
    )
    def access_key(principal: Annotated[Principal, Depends(admin)]) -> AccessKey:
        return service(context).access_key(principal)

    @routes.put(
        "/integrations/tailscale",
        response_model=AccessKey,
        openapi_extra=mutation_policy("admin"),
    )
    def store_access_key(
        value: AccessKeyInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> AccessKey:
        return service(context).store_access_key(
            principal, value.key.get_secret_value(), value.revision, idempotency_key(request)
        )

    @routes.delete(
        "/integrations/tailscale",
        response_model=AccessKey,
        openapi_extra=mutation_policy("admin"),
    )
    def delete_access_key(
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
    ) -> AccessKey:
        return service(context).delete_access_key(principal, revision, idempotency_key(request))

    return routes
