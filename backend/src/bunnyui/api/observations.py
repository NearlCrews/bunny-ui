"""Supported observation reads and durable metadata mutations."""

from datetime import UTC
from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.events import OpenStreams, response
from bunnyui.api.schemas import (
    EventEnvelope,
    Plugins,
    PluginView,
    StreamExpired,
    StreamResync,
    Watch,
)
from bunnyui.domain.auth import AuthError, Principal, digest
from bunnyui.domain.observations import Snapshot, WorkReceipt
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    ConnectionType,
    EvidenceType,
    InvalidWorkspaceFilter,
    ProtocolName,
    TimeRange,
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
)
from fastapi import APIRouter, Depends, Header, Path, Query, Request
from pydantic import AwareDatetime
from starlette.responses import StreamingResponse


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    streams = OpenStreams()
    observe = context.require("observe:read")
    admin = context.require("admin")

    @routes.get("/snapshot", response_model=Snapshot, openapi_extra=policy("observe:read"))
    def snapshot(_principal: Annotated[Principal, Depends(observe)]) -> Snapshot:
        return context.observations.snapshot()

    @routes.get("/workspace", response_model=Workspace, openapi_extra=policy("observe:read"))
    def workspace(
        request: Request,
        _principal: Annotated[Principal, Depends(observe)],
        protocol: Annotated[ProtocolName | None, Query()] = None,
        network: Annotated[str | None, Query(max_length=120)] = None,
        source: Annotated[str | None, Query(max_length=120)] = None,
        connection: Annotated[ConnectionType | None, Query()] = None,
        evidence: Annotated[EvidenceType | None, Query()] = None,
        search: Annotated[str, Query(max_length=120)] = "",
        watched: bool | None = None,
        node: Annotated[str | None, Query(max_length=120)] = None,
        since: AwareDatetime | None = None,
        until: AwareDatetime | None = None,
    ) -> Workspace:
        allowed = {
            "protocol",
            "network",
            "source",
            "connection",
            "evidence",
            "search",
            "watched",
            "node",
            "since",
            "until",
        }
        if set(request.query_params) - allowed:
            raise InvalidWorkspaceFilter("query")
        if any(len(request.query_params.getlist(key)) > 1 for key in request.query_params):
            raise AuthError("invalid_request", 422)
        if (since is None) != (until is None):
            raise AuthError("invalid_time_range", 422)
        try:
            period = (
                TimeRange(since.astimezone(UTC), until.astimezone(UTC))
                if since is not None and until is not None
                else DEFAULT_RANGE
            )
            query = WorkspaceQuery(
                WorkspaceFilters(
                    protocol, network, source, connection, evidence, search, watched, node
                ),
                period,
                use_default_range=since is None,
            )
        except InvalidWorkspaceFilter:
            raise
        except (ValueError, OverflowError) as error:
            raise AuthError("invalid_time_range", 422) from error
        return context.observations.workspace(query)

    @routes.put(
        "/nodes/{id}/watched",
        response_model=WorkReceipt,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def watch(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: Watch,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> WorkReceipt:
        key = digest(f"{principal.kind}:{principal.id}:node.watch:{idempotency_key(request)}")
        return context.observations.enqueue_watch(id, body.watched, key)

    @routes.get("/plugins", response_model=Plugins, openapi_extra=policy("observe:read"))
    def plugins(_principal: Annotated[Principal, Depends(observe)]) -> Plugins:
        return Plugins(
            items=[
                PluginView(
                    id=item.id,
                    version=item.version,
                    contract_version=item.contract_version,
                    capabilities=sorted(item.capabilities),
                    required_permissions=sorted(item.required_permissions),
                    lifecycle=list(item.lifecycle),
                    configuration_schema=item.configuration_schema,
                    kind=item.kind,
                    source_kind=item.source_kind,
                )
                for item in context.plugins.manifests()
            ]
        )

    @routes.get(
        "/events",
        response_class=StreamingResponse,
        response_model=EventEnvelope | StreamResync | StreamExpired,
        openapi_extra={
            **policy("observe:read"),
            "x-stream-controls": {
                "resync": StreamResync.model_json_schema(),
                "session_expired": StreamExpired.model_json_schema(),
            },
            "x-event-envelope": {"$ref": "#/components/schemas/EventEnvelope"},
        },
        responses={
            200: {
                "content": {
                    "text/event-stream": {
                        "schema": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/EventEnvelope"},
                                {"$ref": "#/components/schemas/StreamResync"},
                                {"$ref": "#/components/schemas/StreamExpired"},
                            ]
                        }
                    }
                }
            }
        },
    )
    def events(
        request: Request,
        principal: Annotated[Principal, Depends(observe)],
        after: Annotated[
            str | None, Query(max_length=64, description="Snapshot cursor to start after.")
        ] = None,
        last_event_id: Annotated[
            str | None,
            Header(
                alias="Last-Event-ID",
                description="Resume cursor. This takes precedence over after. Supply one cursor.",
            ),
        ] = None,
    ) -> StreamingResponse:
        return response(
            context,
            streams,
            principal,
            request,
            last_event_id if last_event_id is not None else after,
        )

    return routes
