"""Questions to a model, their threads, and the settings of the provider."""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Literal

from bunnyui.api.context import (
    Context,
    idempotency_key,
    mutation_policy,
    permissions_policy,
    policy,
)
from bunnyui.api.schemas import Input
from bunnyui.api.virtual_nodes import Revision
from bunnyui.domain.analysis_runs import MAX_KEY, MAX_QUESTION, Budgets, Run, Thread, ThreadSummary
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.workspace import (
    ConnectionType,
    EvidenceType,
    TimeRange,
    WorkspaceFilters,
)
from bunnyui.services.analysis_runs import READ, SEND, Question, QuestionService
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.services.analysis_views import (
    AvailabilityView,
    Payload,
    PreviewView,
    RunView,
    SettingsView,
    ThreadView,
    availability,
    payload,
    preview_view,
    run_view,
    thread_view,
)
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, Field, SecretStr

type Name = Annotated[str, Field(min_length=1, max_length=120)]
type Time = Annotated[AwareDatetime, Field(strict=False)]
type Amount = Annotated[int, Field(ge=1, le=10**9)]


class WindowInput(Input):
    since: Time
    until: Time


class FilterInput(Input):
    protocol: Literal["meshtastic", "meshcore"] | None = None
    network: Name | None = None
    source: Name | None = None
    connection: ConnectionType | None = None
    evidence: EvidenceType | None = None
    search: Annotated[str, Field(max_length=200)] = ""
    watched: bool | None = None
    node: Name | None = None


class QuestionInput(Input):
    question: Annotated[str, Field(min_length=1, max_length=4 * MAX_QUESTION)]
    thread_id: Annotated[str | None, Field(min_length=1, max_length=36)] = None
    # Keep the window, the filters, and the cutoff of the thread's last question.
    keep_scope: bool = False
    window: WindowInput | None = None
    filters: FilterInput = FilterInput()
    transmitter: Name | None = None
    receiver: Name | None = None


class StartInput(Input):
    preview_id: Annotated[str, Field(min_length=1, max_length=36)]


class ProviderInput(Input):
    revision: Revision
    enabled: bool
    model: Annotated[str, Field(min_length=1, max_length=80)]
    # Millionths of a US dollar.
    run_limit: Amount
    day_limit: Amount
    month_limit: Amount


class ProviderKeyInput(Input):
    revision: Revision
    key: Annotated[SecretStr, Field(min_length=1, max_length=MAX_KEY)]


def questions(context: Context) -> QuestionService:
    if context.questions is None:
        raise AuthError("analysis_unavailable", 503)
    return context.questions


def provider(context: Context) -> AnalysisSettingsService:
    if context.analysis_settings is None:
        raise AuthError("analysis_unavailable", 503)
    return context.analysis_settings


def _utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        # A valid local time near the first or last year can have no UTC equivalent.
        raise AuthError("invalid_time_range", 422) from None


def _question(value: QuestionInput) -> Question:
    window = value.window
    return Question(
        value.question,
        value.thread_id,
        value.keep_scope,
        TimeRange(_utc(window.since), _utc(window.until)) if window is not None else None,
        WorkspaceFilters(**value.filters.model_dump()),
        value.transmitter,
        value.receiver,
    )


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/analysis")
    read, send = Depends(context.require_all(READ)), Depends(context.require_all(SEND))
    admin = Depends(context.require("admin"))
    reads = permissions_policy(READ, retried=False)

    def view(found: tuple[Thread, Run]) -> RunView:
        thread, run = found
        service = questions(context)
        return run_view(thread, run, service.labels(thread), service.clock())

    @routes.get("/availability", response_model=AvailabilityView, openapi_extra=reads)
    def available(principal: Annotated[Principal, read]) -> AvailabilityView:
        service = questions(context)
        return availability(principal, service.standing(principal), service.now(principal))

    @routes.post("/preview", response_model=PreviewView, status_code=201, openapi_extra=reads)
    def preview(value: QuestionInput, principal: Annotated[Principal, read]) -> PreviewView:
        """Return the exact text that a start would send. This call sends nothing."""
        service = questions(context)
        thread, run = service.preview(principal, _question(value))
        return preview_view(
            principal, service.standing(principal), thread, run, service.labels(thread)
        )

    @routes.post(
        "/runs",
        response_model=RunView,
        status_code=202,
        openapi_extra=permissions_policy(SEND, retried=False),
    )
    def start(value: StartInput, principal: Annotated[Principal, send]) -> RunView:
        """Send a previewed question. A repeat of this call returns the same run."""
        return view(questions(context).start(principal, value.preview_id))

    @routes.get("/runs/{run_id}", response_model=RunView, openapi_extra=reads)
    def run(run_id: str, principal: Annotated[Principal, read]) -> RunView:
        return view(questions(context).run(principal, run_id))

    @routes.post("/runs/{run_id}/cancel", response_model=RunView, openapi_extra=reads)
    def cancel(run_id: str, principal: Annotated[Principal, read]) -> RunView:
        """Start nothing new. A request that already left can still cost money."""
        return view(questions(context).cancel(principal, run_id))

    @routes.get("/runs/{run_id}/payloads", response_model=list[Payload], openapi_extra=reads)
    def payloads(run_id: str, principal: Annotated[Principal, read]) -> list[Payload]:
        """Return the exact text of each request of a run, and whether it left."""
        _thread, found = questions(context).run(principal, run_id)
        return [payload(turn) for turn in found.turns]

    @routes.get("/threads", response_model=list[ThreadSummary], openapi_extra=reads)
    def threads(principal: Annotated[Principal, read]) -> tuple[ThreadSummary, ...]:
        return questions(context).threads(principal)

    @routes.get("/threads/{thread_id}", response_model=ThreadView, openapi_extra=reads)
    def thread(thread_id: str, principal: Annotated[Principal, read]) -> ThreadView:
        service = questions(context)
        found = service.thread(principal, thread_id)
        return thread_view(found, service.labels(found), service.clock())

    @routes.delete("/threads/{thread_id}", status_code=204, openapi_extra=reads)
    def delete_thread(thread_id: str, principal: Annotated[Principal, read]) -> Response:
        questions(context).delete_thread(principal, thread_id)
        return Response(status_code=204)

    @routes.get("/provider", response_model=SettingsView, openapi_extra=policy("admin"))
    def settings(principal: Annotated[Principal, admin]) -> SettingsView:
        return _settings(provider(context), principal)

    @routes.put("/provider", response_model=SettingsView, openapi_extra=mutation_policy("admin"))
    def save_settings(
        value: ProviderInput, request: Request, principal: Annotated[Principal, admin]
    ) -> SettingsView:
        provider(context).save(
            principal,
            value.revision,
            value.enabled,
            value.model,
            Budgets(value.run_limit, value.day_limit, value.month_limit),
            idempotency_key(request),
        )
        return _settings(provider(context), principal)

    @routes.put(
        "/provider/key", response_model=SettingsView, openapi_extra=mutation_policy("admin")
    )
    def store_key(
        value: ProviderKeyInput, request: Request, principal: Annotated[Principal, admin]
    ) -> SettingsView:
        provider(context).store_key(
            principal, value.key.get_secret_value(), value.revision, idempotency_key(request)
        )
        return _settings(provider(context), principal)

    @routes.delete(
        "/provider/key", response_model=SettingsView, openapi_extra=mutation_policy("admin")
    )
    def delete_key(
        request: Request,
        principal: Annotated[Principal, admin],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
    ) -> SettingsView:
        provider(context).delete_key(principal, revision, idempotency_key(request))
        return _settings(provider(context), principal)

    return routes


def _settings(service: AnalysisSettingsService, principal: Principal) -> SettingsView:
    standing = service.standing(principal)
    settings = replace(standing.settings, key=standing.settings.key.at(standing.at))
    return SettingsView(settings, standing.spending, standing.fixture_mode)
