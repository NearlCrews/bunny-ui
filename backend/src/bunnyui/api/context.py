"""Injected service interfaces and authentication dependencies for HTTP routes."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, cast
from uuid import UUID

from bunnyui.api.middleware import ORIGIN
from bunnyui.domain.auth import AuthError, Principal, digest
from bunnyui.services.analysis_runs import QuestionService
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import AuthService, actor_id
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
from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer

COOKIE = "ht_session"
BEARER = HTTPBearer(auto_error=False, scheme_name="ApiCredential")
SESSION = APIKeyCookie(name=COOKIE, auto_error=False, scheme_name="OwnerSession")


def request_origin(request: Request) -> str:
    """The one origin that this request may come from, as `RequestBoundary` decided it."""
    return cast(str, request.scope["state"][ORIGIN])


@dataclass(frozen=True)
class Context:
    auth: AuthService
    observations: ObservationService
    plugins: PluginLoader
    ready: Callable[[], bool]
    sources: SourceService | None = None
    history: HistoryService | None = None
    workspace_pages: WorkspacePageService | None = None
    identities: IdentityService | None = None
    commands: CommandService | None = None
    rules: RuleService | None = None
    virtual_nodes: VirtualNodeService | None = None
    messages: MessageService | None = None
    decoding: DecodingService | None = None
    publications: PublicationService | None = None
    analytics: AnalyticsService | None = None
    questions: QuestionService | None = None
    analysis_settings: AnalysisSettingsService | None = None
    weather: WeatherService | None = None
    movements: MovementService | None = None
    radio_setup: RadioSetupService | None = None
    fleet: FleetService | None = None
    owner_management: OwnerService | None = None
    updates: UpdateService | None = None
    web_name: WebNameService | None = None

    def principal(
        self,
        request: Request,
        _bearer: Annotated[HTTPAuthorizationCredentials | None, Security(BEARER)] = None,
        _session: Annotated[str | None, Security(SESSION)] = None,
    ) -> Principal:
        return self.auth.authenticate(
            request.headers.get("authorization"), request.cookies.get(COOKIE)
        )

    def require(self, permission: str) -> Callable[..., Principal]:
        def dependency(
            request: Request, principal: Annotated[Principal, Depends(self.principal)]
        ) -> Principal:
            if permission not in principal.permissions:
                raise AuthError("permission_denied", 403)
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                self.check_origin(request, bearer=principal.kind == "credential")
            return principal

        return dependency

    def require_all(self, permissions: tuple[str, ...]) -> Callable[..., Principal]:
        """Refuse a caller before a route can say anything about its service."""
        first, *others = permissions

        def dependency(
            principal: Annotated[Principal, Depends(self.require(first))],
        ) -> Principal:
            if not principal.permissions.issuperset(others):
                raise AuthError("permission_denied", 403)
            return principal

        return dependency

    def check_origin(self, request: Request, *, bearer: bool = False) -> None:
        if not bearer and request.headers.get("origin") != request_origin(request):
            raise AuthError("origin_denied", 403)


def idempotency_key(request: Request) -> str:
    raw = request.headers.get("idempotency-key", "")
    try:
        parsed = UUID(raw)
        if str(parsed) != raw.lower():
            raise ValueError
    except ValueError as exc:
        raise AuthError("invalid_idempotency_key", 422) from exc
    return str(parsed)


def request_key(principal: Principal, request: Request, operation: str) -> str:
    """Bind a repeatable request to its caller and its operation."""
    return digest(f"{actor_id(principal)}:{operation}:{idempotency_key(request)}")


def policy(permission: str) -> dict[str, object]:
    return {"x-permission": permission}


PUBLIC: dict[str, object] = {"x-public": True}


def mutation_policy(permission: str) -> dict[str, object]:
    return {
        **policy(permission),
        "parameters": [
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "description": "UUID retained for this credential and operation for 24 hours.",
                "schema": {"type": "string", "format": "uuid"},
            }
        ],
    }


def permissions_policy(permissions: tuple[str, ...], *, retried: bool = True) -> dict[str, object]:
    """Describe a route that needs several permissions, with a request key when it is retried."""
    base = mutation_policy(permissions[0]) if retried else policy(permissions[0])
    return {**base, "x-required-permissions": list(permissions)}
