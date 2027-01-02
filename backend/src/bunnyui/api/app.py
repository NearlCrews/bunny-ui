"""Application assembly from services, without database or plugin implementation imports."""

from collections.abc import Callable
from pathlib import Path
from threading import Lock
from typing import Annotated, Any
from urllib.parse import urlsplit

from bunnyui.api import (
    analysis,
    analysis_runs,
    auth,
    commands,
    decoding,
    exports,
    fleet,
    history,
    identities,
    messages,
    movements,
    observations,
    owner_management,
    publications,
    radio_setup,
    rules,
    sources,
    updates,
    virtual_nodes,
    weather,
    web_name,
    workspace_pages,
)
from bunnyui.api.context import PUBLIC, Context, policy
from bunnyui.api.errors import install_handlers
from bunnyui.api.middleware import RequestBoundary
from bunnyui.api.schemas import Health, Problem
from bunnyui.domain.auth import Principal
from bunnyui.domain.version import VERSION
from bunnyui.services.analysis_runs import QuestionService
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import AuthService
from bunnyui.services.commands import CommandService
from bunnyui.services.decoding import DecodingService
from bunnyui.services.fleet import FleetService
from bunnyui.services.history import HistoryService
from bunnyui.services.identities import IdentityService
from bunnyui.services.messages import MessageService
from bunnyui.services.movements import MovementService
from bunnyui.services.observations import ObservationService
from bunnyui.services.owner_management import OwnerService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.publications import PublicationService
from bunnyui.services.radio_setup import RadioSetupService
from bunnyui.services.rules import RuleService
from bunnyui.services.sources import SourceService
from bunnyui.services.updates import UpdateService
from bunnyui.services.virtual_nodes import VirtualNodeService
from bunnyui.services.weather import WeatherService
from bunnyui.services.web_name import WebNameService
from bunnyui.services.workspace_pages import WorkspacePageService
from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from starlette.staticfiles import StaticFiles


def create_app(
    access: AuthService,
    observation_service: ObservationService,
    plugins: PluginLoader,
    *,
    public_origin: str,
    allow_insecure_http: bool = False,
    ready: Callable[[], bool] = lambda: True,
    static_dir: Path | None = None,
    web_socket: Path | None = None,
    fleet_service: FleetService | None = None,
    owner_management_service: OwnerService | None = None,
    source_service: SourceService | None = None,
    history_service: HistoryService | None = None,
    workspace_page_service: WorkspacePageService | None = None,
    identity_service: IdentityService | None = None,
    command_service: CommandService | None = None,
    rule_service: RuleService | None = None,
    virtual_node_service: VirtualNodeService | None = None,
    message_service: MessageService | None = None,
    decoding_service: DecodingService | None = None,
    publication_service: PublicationService | None = None,
    analytics_service: AnalyticsService | None = None,
    question_service: QuestionService | None = None,
    analysis_settings_service: AnalysisSettingsService | None = None,
    weather_service: WeatherService | None = None,
    movement_service: MovementService | None = None,
    radio_setup_service: RadioSetupService | None = None,
    update_service: UpdateService | None = None,
    web_name_service: WebNameService | None = None,
) -> FastAPI:
    origin = urlsplit(public_origin)
    if origin.scheme != "https" and not (
        allow_insecure_http
        and origin.scheme == "http"
        and origin.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError("public origin must use HTTPS or explicitly permitted loopback HTTP")
    if not origin.netloc or origin.path or origin.query or origin.fragment or origin.username:
        raise ValueError("public origin must contain only scheme and authority")
    context = Context(
        auth=access,
        observations=observation_service,
        plugins=plugins,
        ready=ready,
        sources=source_service,
        fleet=fleet_service,
        owner_management=owner_management_service,
        history=history_service,
        workspace_pages=workspace_page_service,
        identities=identity_service,
        commands=command_service,
        rules=rule_service,
        virtual_nodes=virtual_node_service,
        messages=message_service,
        decoding=decoding_service,
        publications=publication_service,
        analytics=analytics_service,
        questions=question_service,
        analysis_settings=analysis_settings_service,
        weather=weather_service,
        movements=movement_service,
        radio_setup=radio_setup_service,
        updates=update_service,
        web_name=web_name_service,
    )
    app = FastAPI(
        title="BunnyUI foundation API",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={
            status: {"model": Problem, "description": "Request failed"}
            for status in (400, 401, 403, 404, 408, 409, 413, 422, 429, 503)
        },
    )
    app.add_middleware(RequestBoundary, origin=public_origin, web_socket=web_socket)
    install_handlers(app)
    app.include_router(auth.router(context))
    app.include_router(observations.router(context))
    app.include_router(sources.router(context))
    app.include_router(history.router(context))
    # Before the detail lists, whose path also matches any other name.
    app.include_router(movements.router(context))
    app.include_router(workspace_pages.router(context))
    app.include_router(fleet.router(context))
    app.include_router(owner_management.router(context))
    app.include_router(exports.router(context))
    app.include_router(identities.router(context))
    app.include_router(commands.router(context))
    app.include_router(rules.router(context))
    app.include_router(virtual_nodes.router(context))
    app.include_router(publications.router(context))
    app.include_router(messages.router(context))
    app.include_router(decoding.router(context))
    app.include_router(analysis.router(context))
    app.include_router(analysis_runs.router(context))
    app.include_router(weather.router(context))
    app.include_router(radio_setup.router(context))
    app.include_router(updates.router(context))
    app.include_router(web_name.router(context))

    @app.get("/healthz", response_model=Health, openapi_extra=PUBLIC)
    def health() -> Health:
        return Health(status="ok")

    @app.get(
        "/readyz",
        response_model=Health,
        responses={503: {"model": Health, "description": "The database or schema is unavailable"}},
        openapi_extra=PUBLIC,
    )
    def readiness() -> JSONResponse:
        available = context.ready()
        return JSONResponse(
            {"status": "ready" if available else "unavailable"},
            status_code=200 if available else 503,
        )

    default_schema = app.openapi
    schema_lock = Lock()

    def problem_schema() -> dict[str, Any]:
        with schema_lock:
            if app.openapi_schema is not None:
                return app.openapi_schema
            schema = default_schema()
            for path in schema["paths"].values():
                for operation in path.values():
                    for response in operation.get("responses", {}).values():
                        content = response.get("content", {})
                        plain = content.get("application/json", {})
                        if plain.get("schema", {}).get("$ref") == "#/components/schemas/Problem":
                            content["application/problem+json"] = content.pop("application/json")
            return schema

    app.openapi = problem_schema

    @app.get("/api/v1/openapi.json", openapi_extra=policy("observe:read"))
    def schema(
        _principal: Annotated[Principal, Depends(context.require("observe:read"))],
    ) -> JSONResponse:
        return JSONResponse(app.openapi())

    if static_dir is not None:
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str) -> FileResponse:
            from starlette.exceptions import HTTPException

            if path.startswith(("api/", "healthz/", "readyz/")):
                raise HTTPException(404)
            return FileResponse(static_dir / "index.html")

    return app
