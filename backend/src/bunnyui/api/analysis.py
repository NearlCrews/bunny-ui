"""Calculated facts about the mesh. None of these routes needs a model provider."""

from typing import Annotated, Literal

from bunnyui.api.context import Context, permissions_policy
from bunnyui.api.history_queries import (
    FILTER_PARAMETERS,
    documented_parameters,
    timestamp,
    workspace_query,
)
from bunnyui.domain.analysis import (
    AnalysisResult,
    AnalysisScope,
    ComparisonRequest,
    LinkRequest,
    PatternRequest,
)
from bunnyui.domain.auth import AuthError, Permission, Principal
from bunnyui.domain.weather import WeatherRequest
from bunnyui.domain.workspace import TimeRange
from bunnyui.services.analytics import AnalyticsService
from fastapi import APIRouter, Depends, Request

PERMISSIONS = (Permission.ANALYSIS.value, Permission.OBSERVE.value)
SCOPE_PARAMETERS = frozenset({*FILTER_PARAMETERS, "watched", "since", "until"})


def service(context: Context) -> AnalyticsService:
    if context.analytics is None:
        raise AuthError("analysis_unavailable", 503)
    return context.analytics


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/analysis")
    allowed = Depends(context.require_all(PERMISSIONS))

    @routes.get("/snapshot", response_model=AnalysisResult, openapi_extra=_policy())
    def snapshot(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        return service(context).snapshot(principal, _scope(request))

    @routes.get(
        "/links",
        response_model=AnalysisResult,
        openapi_extra=_policy("transmitter", "receiver", required=("transmitter", "receiver")),
    )
    def links(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        scope = _scope(request, "transmitter", "receiver")
        values = request.query_params
        return service(context).link(
            principal,
            LinkRequest(scope, values.get("transmitter", ""), values.get("receiver", "")),
        )

    @routes.get(
        "/comparison",
        response_model=AnalysisResult,
        openapi_extra=_policy("baseline_since", "baseline_until"),
    )
    def comparison(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        scope = _scope(request, "baseline_since", "baseline_until")
        values = request.query_params
        if ("baseline_since" in values) != ("baseline_until" in values):
            raise AuthError("invalid_time_range", 422)
        baseline = (
            TimeRange(timestamp(values["baseline_since"]), timestamp(values["baseline_until"]))
            if "baseline_since" in values
            else None
        )
        return service(context).compare(principal, ComparisonRequest(scope, baseline))

    @routes.get("/changes", response_model=AnalysisResult, openapi_extra=_policy())
    def changes(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        return service(context).changes(principal, _scope(request))

    @routes.get(
        "/patterns", response_model=AnalysisResult, openapi_extra=_policy("cycle", "time_zone")
    )
    def patterns(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        scope = _scope(request, "cycle", "time_zone")
        values = request.query_params
        cycle = values.get("cycle", "day")
        if cycle not in {"day", "week"}:
            raise AuthError("invalid_request", 422)
        chosen: Literal["day", "week"] = "week" if cycle == "week" else "day"
        return service(context).patterns(
            principal, PatternRequest(scope, chosen, values.get("time_zone", "UTC"))
        )

    @routes.get(
        "/weather",
        response_model=AnalysisResult,
        openapi_extra=_policy("site", "transmitter", "receiver"),
    )
    def weather(request: Request, principal: Annotated[Principal, allowed]) -> AnalysisResult:
        """Show stored weather for a site, a node, both ends of a link, or every site."""
        scope = _scope(request, "site", "transmitter", "receiver")
        values = request.query_params
        return service(context).weather(
            principal,
            WeatherRequest(
                scope, values.get("site"), values.get("transmitter"), values.get("receiver")
            ),
        )

    return routes


def _policy(*extra: str, required: tuple[str, ...] = ()) -> dict[str, object]:
    return {
        **permissions_policy(PERMISSIONS, retried=False),
        "parameters": documented_parameters(
            SCOPE_PARAMETERS | set(extra), required=frozenset(required)
        ),
    }


def _scope(request: Request, *extra: str) -> AnalysisScope:
    if {"limit", "page_cursor"} & set(request.query_params):
        raise AuthError("invalid_request", 422)
    query = workspace_query(request, extra_parameters=frozenset(extra))
    return AnalysisScope(None if query.use_default_range else query.range, query.filters)
