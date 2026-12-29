"""Endpoints for Meshtastic apps: settings, present state, and temporary administration."""

from typing import Annotated, Any

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.virtual_nodes import (
    DEFAULT_PORT,
    MAX_NAME,
    MAX_SESSIONS,
    VirtualNode,
    VirtualNodeSettings,
)
from bunnyui.services.virtual_nodes import (
    CHANGE_PERMISSIONS,
    ENABLE_PERMISSIONS,
    VirtualNodeService,
)
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

Revision = Annotated[int, Field(ge=0, lt=2**31)]


class _SettingsInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=MAX_NAME)]
    source_id: Annotated[str, Field(min_length=1, max_length=120)]
    port: Annotated[int, Field(ge=1024, le=65535)] = DEFAULT_PORT
    target_node_id: Annotated[str | None, Field(min_length=9, max_length=9)] = None
    enabled: bool = False
    lan: bool = False
    tailnet: bool = False
    max_sessions: Annotated[int, Field(ge=1, le=MAX_SESSIONS)] = 8


class VirtualNodeInput(_SettingsInput):
    can_send: bool = True


class VirtualNodeSaveInput(_SettingsInput):
    # A client that does not know this setting must not turn sending on again.
    can_send: bool
    revision: Revision


class VirtualNodeAdministrationInput(Input):
    revision: Revision
    allowed: bool


def service(context: Context) -> VirtualNodeService:
    if context.virtual_nodes is None:
        raise AuthError("virtual_node_service_unavailable", 503)
    return context.virtual_nodes


def _changes(*conditional: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        **mutation_policy("admin"),
        "x-required-permissions": list(CHANGE_PERMISSIONS),
    }
    return {**result, "x-conditional-permissions": list(conditional)} if conditional else result


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    observe, admin = context.require("observe:read"), context.require("admin")
    command = [Depends(context.require("radio:command"))]

    @routes.get(
        "/virtual-nodes",
        response_model=list[VirtualNode],
        openapi_extra=policy("observe:read"),
    )
    def nodes(principal: Annotated[Principal, Depends(observe)]) -> tuple[VirtualNode, ...]:
        return service(context).nodes(principal)

    @routes.post(
        "/virtual-nodes",
        response_model=VirtualNode,
        status_code=201,
        dependencies=command,
        openapi_extra=_changes(*ENABLE_PERMISSIONS),
    )
    def create(
        value: VirtualNodeInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> VirtualNode:
        settings = VirtualNodeSettings(**value.model_dump())
        return service(context).create(principal, settings, idempotency_key(request))

    @routes.put(
        "/virtual-nodes/{node_id}",
        response_model=VirtualNode,
        dependencies=command,
        openapi_extra=_changes(*ENABLE_PERMISSIONS),
    )
    def save(
        node_id: str,
        value: VirtualNodeSaveInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> VirtualNode:
        settings = VirtualNodeSettings(**value.model_dump(exclude={"revision"}))
        return service(context).save(
            principal, node_id, value.revision, settings, idempotency_key(request)
        )

    @routes.delete(
        "/virtual-nodes/{node_id}", status_code=204, dependencies=command, openapi_extra=_changes()
    )
    def delete(
        node_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
    ) -> Response:
        service(context).delete(principal, node_id, revision, idempotency_key(request))
        return Response(status_code=204)

    @routes.put(
        "/virtual-nodes/{node_id}/administration",
        response_model=VirtualNode,
        dependencies=command,
        openapi_extra=_changes(),
    )
    def administration(
        node_id: str,
        value: VirtualNodeAdministrationInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> VirtualNode:
        return service(context).set_administration(
            principal, node_id, value.revision, value.allowed, idempotency_key(request)
        )

    return routes
