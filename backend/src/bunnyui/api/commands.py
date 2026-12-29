"""Manual diagnostics expose durable status, explicit readiness, and pause control."""

from typing import Annotated, Literal

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.command_views import CommandControl, CommandPage, NodeCommandCapabilities
from bunnyui.domain.commands import Command
from bunnyui.services.commands import CommandService
from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field


class CommandPauseInput(Input):
    paused: bool
    revision: Annotated[int, Field(ge=0, lt=2**63)]
    epoch: Annotated[str, Field(min_length=36, max_length=36)]


class CommandSubmitInput(Input):
    node_id: Annotated[str, Field(min_length=1, max_length=120)]
    source_id: Annotated[str, Field(min_length=1, max_length=120)]
    # Only a rule sends channel messages, so a request cannot name them.
    operation: Literal[
        "traceroute",
        "request_node_info",
        "request_position",
        "request_telemetry",
        "request_neighbor_info",
    ]
    epoch: Annotated[str, Field(min_length=36, max_length=36)]
    channel_index: Annotated[int, Field(ge=0, le=7)] = 0
    hop_limit: Annotated[int | None, Field(ge=0, le=7)] = None
    response_timeout_seconds: Annotated[int, Field(ge=5, le=600)] = 60
    ttl_seconds: Annotated[int, Field(ge=30, le=86400)] = 3600


def service(context: Context) -> CommandService:
    if context.commands is None:
        raise AuthError("command_service_unavailable", 503)
    return context.commands


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    observe = context.require("observe:read")
    radio = context.require("radio:command")
    admin = context.require("admin")

    @routes.get(
        "/commands/control", response_model=CommandControl, openapi_extra=policy("observe:read")
    )
    def control(principal: Annotated[Principal, Depends(observe)]) -> CommandControl:
        return service(context).control(principal)

    @routes.put(
        "/commands/control",
        response_model=CommandControl,
        dependencies=[Depends(admin)],
        openapi_extra={
            **mutation_policy("radio:command"),
            "x-required-permissions": ["radio:command", "admin"],
        },
    )
    def pause(
        value: CommandPauseInput,
        request: Request,
        principal: Annotated[Principal, Depends(radio)],
    ) -> CommandControl:
        return service(context).set_paused(
            principal,
            value.paused,
            value.revision,
            idempotency_key(request),
            value.epoch,
        )

    @routes.get(
        "/nodes/{node_id}/commands/capabilities",
        response_model=NodeCommandCapabilities,
        openapi_extra=policy("observe:read"),
    )
    def capabilities(
        node_id: str,
        principal: Annotated[Principal, Depends(observe)],
    ) -> NodeCommandCapabilities:
        return service(context).capabilities(principal, node_id)

    @routes.post(
        "/commands",
        response_model=Command,
        status_code=202,
        openapi_extra=mutation_policy("radio:command"),
    )
    def submit(
        value: CommandSubmitInput,
        request: Request,
        principal: Annotated[Principal, Depends(radio)],
    ) -> Command:
        return service(context).submit(
            principal,
            request_key=idempotency_key(request),
            operation=Operation(value.operation),
            **value.model_dump(exclude={"operation"}),
        )

    @routes.get("/commands", response_model=CommandPage, openapi_extra=policy("observe:read"))
    def page(
        principal: Annotated[Principal, Depends(observe)],
        source_id: Annotated[str | None, Query(max_length=120)] = None,
        after: Annotated[str | None, Query(max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        node_id: Annotated[str | None, Query(max_length=120)] = None,
    ) -> CommandPage:
        return service(context).page(principal, source_id, after, limit, node_id)

    @routes.get(
        "/commands/{command_id}", response_model=Command, openapi_extra=policy("observe:read")
    )
    def get(command_id: str, principal: Annotated[Principal, Depends(observe)]) -> Command:
        return service(context).get(principal, command_id)

    @routes.post(
        "/commands/{command_id}/cancel",
        response_model=Command,
        openapi_extra={
            **mutation_policy("authenticated"),
            "x-permission-alternatives": [["radio:command"], ["messages:send", "messages:read"]],
        },
    )
    def cancel(
        command_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(context.principal)],
    ) -> Command:
        """Radio operators can cancel any waiting command. Senders can cancel their own messages."""
        context.check_origin(request, bearer=principal.kind == "credential")
        return service(context).cancel(principal, command_id, idempotency_key(request))

    return routes
