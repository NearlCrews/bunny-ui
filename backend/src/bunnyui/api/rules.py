"""Rules, their versions and history, the shared automation settings, and Attention."""

from collections.abc import Mapping
from dataclasses import fields
from typing import Annotated, Any, Literal

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.errors import DefinitionRefused
from bunnyui.api.schemas import Input
from bunnyui.domain.alerts import AlertEvent, AlertRadios, Alerts, NewAlert
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.rule_catalog import RuleCatalog
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import RuleDefinition, RuleError
from bunnyui.domain.rule_preview import (
    MAX_SAMPLES,
    PreviewSample,
    RulePreview,
    SampleClass,
    SampleReception,
)
from bunnyui.domain.rule_views import (
    Attention,
    AutomationSettings,
    RuleCheck,
    RuleDetail,
    RuleSummary,
    RuleVersion,
    RunFilter,
    RunPage,
    SettingsChange,
)
from bunnyui.services.rules import RuleService
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BeforeValidator, Field


def _decode(value: object) -> RuleDefinition:
    try:
        return decode_definition(value)
    except RuleError as error:
        raise DefinitionRefused(error) from error


Definition = Annotated[RuleDefinition, BeforeValidator(_decode)]
Revision = Annotated[int, Field(ge=0, lt=2**31)]
Identifier = Annotated[str, Field(min_length=1, max_length=120)]
Number = Annotated[float, Field(ge=-1_000, le=1_000)]


class RuleCreateInput(Input):
    # A caller cannot create an enabled rule, and only a model's own route makes a generated one.
    origin: Literal["custom", "template"] = "custom"
    definition: Definition


class RuleSaveInput(Input):
    revision: Revision
    definition: Definition


class RuleRevisionInput(Input):
    revision: Revision


class RuleValidateInput(Input):
    definition: Definition


class SampleReceptionInput(Input):
    source_id: Identifier
    channel_index: Annotated[int, Field(ge=0, le=7)] = 0
    via_mqtt: bool = False
    snr_db: Number | None = None
    rssi_dbm: Number | None = None
    hops_away: Annotated[int | None, Field(ge=0, le=7)] = None


class PreviewSampleInput(Input):
    label: Annotated[str, Field(max_length=120)] = ""
    node_id: Identifier | None = None
    source_id: Identifier | None = None
    packet_id: Annotated[int, Field(ge=1, lt=2**32)] = 1
    text: Annotated[str | None, Field(max_length=240)] = None
    receptions: list[SampleReceptionInput] = Field(
        default_factory=list[SampleReceptionInput], max_length=16
    )
    ingest_class: SampleClass = "live"
    possible_replay: bool = False
    mqtt_only: bool = False
    after_seconds: Annotated[int, Field(ge=0, le=86_400)] = 0

    def sample(self) -> PreviewSample:
        values = {item.name: getattr(self, item.name) for item in fields(PreviewSample)}
        values["receptions"] = tuple(
            SampleReception(**item.model_dump()) for item in self.receptions
        )
        return PreviewSample(**values)


class RulePreviewInput(Input):
    definition: Definition
    rule_id: Identifier | None = None
    samples: list[PreviewSampleInput] = Field(
        default_factory=list[PreviewSampleInput], max_length=MAX_SAMPLES
    )


class AutomationSettingsInput(Input):
    revision: Revision
    automation_paused: bool
    source_budget_ms: Annotated[int, Field(ge=0, lt=2**31)]
    network_budget_ms: Annotated[int, Field(ge=0, lt=2**31)]
    accept_clock: bool = False


class AlertInput(Input):
    radios: AlertRadios
    event: AlertEvent
    node_id: Identifier | None = None


class AlertOfferInput(Input):
    accept: bool


def service(context: Context) -> RuleService:
    if context.rules is None:
        raise AuthError("rule_service_unavailable", 503)
    return context.rules


def _changes(*permissions: str) -> dict[str, Any]:
    extra: Mapping[str, object] = mutation_policy("rules:manage")
    return {**extra, "x-conditional-permissions": list(permissions)} if permissions else {**extra}


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    manage = context.require("rules:manage")
    observe = context.require("observe:read")
    read = policy("rules:manage")
    # What enabling a rule can need, depending on its actions and conditions.
    action_permissions = ("radio:command", "messages:send", "messages:read", "admin")

    @routes.get("/rules", response_model=list[RuleSummary], openapi_extra=read)
    def rules(
        principal: Annotated[Principal, Depends(manage)],
    ) -> list[RuleSummary]:
        return list(service(context).rules(principal))

    @routes.post("/rules", response_model=RuleDetail, status_code=201, openapi_extra=_changes())
    def create(
        value: RuleCreateInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).create(
            principal, value.definition, value.origin, idempotency_key(request)
        )

    @routes.get("/rules/catalog", response_model=RuleCatalog, openapi_extra=read)
    def catalog(
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleCatalog:
        return service(context).catalog(principal)

    @routes.get("/rules/settings", response_model=AutomationSettings, openapi_extra=read)
    def settings(
        principal: Annotated[Principal, Depends(manage)],
    ) -> AutomationSettings:
        return service(context).settings(principal)

    @routes.put(
        "/rules/settings",
        response_model=AutomationSettings,
        openapi_extra=_changes("radio:command"),
    )
    def save_settings(
        value: AutomationSettingsInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> AutomationSettings:
        change = SettingsChange(**value.model_dump(exclude={"revision"}))
        return service(context).save_settings(
            principal, change, value.revision, idempotency_key(request)
        )

    @routes.post("/rules/validate", response_model=RuleCheck, openapi_extra=read)
    def validate(
        value: RuleValidateInput,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleCheck:
        return service(context).validate(principal, value.definition)

    @routes.post("/rules/preview", response_model=RulePreview, openapi_extra=read)
    def preview(
        value: RulePreviewInput,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RulePreview:
        samples = tuple(item.sample() for item in value.samples)
        return service(context).preview(principal, value.definition, samples, value.rule_id)

    @routes.get("/rules/{rule_id}", response_model=RuleDetail, openapi_extra=read)
    def rule(
        rule_id: str,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).rule(principal, rule_id)

    @routes.put("/rules/{rule_id}", response_model=RuleDetail, openapi_extra=_changes())
    def save(
        rule_id: str,
        value: RuleSaveInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).save(
            principal, rule_id, value.revision, value.definition, idempotency_key(request)
        )

    @routes.delete("/rules/{rule_id}", status_code=204, openapi_extra=_changes())
    def delete(
        rule_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
        revision: Annotated[int, Query(ge=0, lt=2**31)],
    ) -> Response:
        service(context).delete(principal, rule_id, revision, idempotency_key(request))
        return Response(status_code=204)

    @routes.post(
        "/rules/{rule_id}/enable",
        response_model=RuleDetail,
        openapi_extra=_changes(*action_permissions),
    )
    def enable(
        rule_id: str,
        value: RuleRevisionInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).enable(principal, rule_id, value.revision, idempotency_key(request))

    @routes.post(
        "/rules/{rule_id}/resume",
        response_model=RuleDetail,
        openapi_extra=_changes(*action_permissions),
    )
    def resume(
        rule_id: str,
        value: RuleRevisionInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).resume(principal, rule_id, value.revision, idempotency_key(request))

    @routes.post("/rules/{rule_id}/pause", response_model=RuleDetail, openapi_extra=_changes())
    def pause(
        rule_id: str,
        value: RuleRevisionInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).pause(principal, rule_id, value.revision, idempotency_key(request))

    @routes.post("/rules/{rule_id}/disable", response_model=RuleDetail, openapi_extra=_changes())
    def disable(
        rule_id: str,
        value: RuleRevisionInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleDetail:
        return service(context).disable(
            principal, rule_id, value.revision, idempotency_key(request)
        )

    @routes.get(
        "/rules/{rule_id}/versions/{version}", response_model=RuleVersion, openapi_extra=read
    )
    def version(
        rule_id: str,
        version: int,
        principal: Annotated[Principal, Depends(manage)],
    ) -> RuleVersion:
        return service(context).version(principal, rule_id, version)

    @routes.get("/rules/{rule_id}/runs", response_model=RunPage, openapi_extra=read)
    def runs(
        rule_id: str,
        principal: Annotated[Principal, Depends(manage)],
        after: Annotated[str | None, Query(max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        outcome: RunFilter = "all",
    ) -> RunPage:
        return service(context).runs(principal, rule_id, after, limit, outcome)

    @routes.get("/alerts", response_model=Alerts, openapi_extra=read)
    def alerts(principal: Annotated[Principal, Depends(manage)]) -> Alerts:
        return service(context).alerts(principal)

    @routes.post("/alerts", response_model=Alerts, status_code=201, openapi_extra=_changes())
    def add_alert(
        value: AlertInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> Alerts:
        alert = NewAlert(value.radios, value.event, value.node_id)
        return service(context).add_alert(principal, alert, idempotency_key(request))

    @routes.post("/alerts/offer", response_model=Alerts, openapi_extra=_changes())
    def answer_offer(
        value: AlertOfferInput,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> Alerts:
        return service(context).answer_offer(principal, value.accept, idempotency_key(request))

    @routes.get("/attention", response_model=Attention, openapi_extra=policy("observe:read"))
    def attention(principal: Annotated[Principal, Depends(observe)]) -> Attention:
        return service(context).attention(principal)

    @routes.post(
        "/attention/{notice_id}/acknowledge", response_model=Attention, openapi_extra=_changes()
    )
    def acknowledge(
        notice_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(manage)],
    ) -> Attention:
        return service(context).acknowledge(principal, notice_id, idempotency_key(request))

    return routes
