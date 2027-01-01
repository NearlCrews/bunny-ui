"""Owner sessions and credential administration through the access service."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from bunnyui.api.context import (
    COOKIE,
    PUBLIC,
    Context,
    idempotency_key,
    mutation_policy,
    policy,
    request_origin,
)
from bunnyui.api.pagination import decode, encode
from bunnyui.api.schemas import (
    AuditPage,
    CredentialInput,
    Credentials,
    CredentialView,
    Identity,
    IssuedCredential,
    Login,
    PasswordChange,
    Sessions,
    SessionView,
    Setup,
    SetupStatus,
)
from bunnyui.domain.auth import AuthError, Credential, Principal
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime


def identity(principal: Principal) -> Identity:
    return Identity(
        username=principal.username,
        permissions=sorted(principal.permissions),
        session_id=principal.id if principal.kind == "session" else None,
    )


def credential_view(row: Credential) -> CredentialView:
    return CredentialView(
        id=row.id,
        name=row.name,
        scopes=list(row.scopes),
        created_at=row.created_at,
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
    )


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    admin = context.require("admin")
    authenticated = context.principal

    def address(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def secure(request: Request) -> bool:
        return request_origin(request).startswith("https://")

    def cookie(request: Request, response: Response, token: str) -> None:
        response.set_cookie(
            COOKIE,
            token,
            max_age=90 * 86400,
            httponly=True,
            secure=secure(request),
            samesite="strict",
            path="/",
        )

    @routes.get("/setup/status", response_model=SetupStatus, openapi_extra=PUBLIC)
    def status() -> SetupStatus:
        return SetupStatus(claimed=context.auth.claimed())

    @routes.post("/setup", response_model=Identity, openapi_extra=PUBLIC)
    def setup(body: Setup, request: Request, response: Response) -> Identity:
        context.check_origin(request)
        principal, token = context.auth.setup(body.setup_token, body.username, body.password)
        cookie(request, response, token)
        return identity(principal)

    @routes.post("/auth/login", response_model=Identity, openapi_extra=PUBLIC)
    def login(body: Login, request: Request, response: Response) -> Identity:
        context.check_origin(request)
        principal, token = context.auth.login(body.username, body.password, address(request))
        cookie(request, response, token)
        return identity(principal)

    @routes.get("/auth/me", response_model=Identity, openapi_extra=policy("authenticated"))
    def me(principal: Annotated[Principal, Depends(authenticated)]) -> Identity:
        return identity(principal)

    @routes.post("/auth/logout", status_code=204, openapi_extra=policy("authenticated"))
    def logout(
        request: Request, principal: Annotated[Principal, Depends(authenticated)]
    ) -> Response:
        context.check_origin(request, bearer=principal.kind == "credential")
        context.auth.logout(principal)
        response = Response(status_code=204)
        response.delete_cookie(
            COOKIE, path="/", httponly=True, secure=secure(request), samesite="strict"
        )
        return response

    @routes.post("/auth/password", status_code=204, openapi_extra=policy("authenticated"))
    def change_password(
        body: PasswordChange,
        request: Request,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> Response:
        context.check_origin(request, bearer=principal.kind == "credential")
        context.auth.change_password(
            principal, body.current_password, body.new_password, address(request)
        )
        return Response(status_code=204)

    @routes.get("/auth/sessions", response_model=Sessions, openapi_extra=policy("admin"))
    def sessions(
        principal: Annotated[Principal, Depends(admin)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        after: Annotated[str | None, Query(max_length=256)] = None,
    ) -> Sessions:
        rows = context.auth.sessions(principal, limit + 1, decode(after))
        visible = rows[:limit]
        return Sessions(
            items=[
                SessionView(
                    id=row.id,
                    created_at=row.created_at,
                    last_seen_at=row.last_seen_at,
                    expires_at=row.expires_at,
                    revoked_at=row.revoked_at,
                    current=principal.kind == "session" and row.id == principal.id,
                )
                for row in visible
            ],
            next_cursor=encode(visible[-1].created_at, visible[-1].id)
            if len(rows) > limit
            else None,
        )

    @routes.delete("/auth/sessions/{id}", status_code=204, openapi_extra=policy("admin"))
    def revoke_session(id: UUID, principal: Annotated[Principal, Depends(admin)]) -> Response:
        context.auth.revoke_session(principal, str(id))
        return Response(status_code=204)

    @routes.get("/auth/credentials", response_model=Credentials, openapi_extra=policy("admin"))
    def credentials(
        principal: Annotated[Principal, Depends(admin)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        after: Annotated[str | None, Query(max_length=256)] = None,
    ) -> Credentials:
        rows = context.auth.credentials(principal, limit + 1, decode(after))
        visible = rows[:limit]
        return Credentials(
            items=[credential_view(row) for row in visible],
            next_cursor=encode(visible[-1].created_at, visible[-1].id)
            if len(rows) > limit
            else None,
        )

    @routes.post(
        "/auth/credentials",
        response_model=IssuedCredential,
        status_code=201,
        openapi_extra=mutation_policy("admin"),
    )
    def issue(
        body: CredentialInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> IssuedCredential:
        row, token = context.auth.issue_credential(
            principal,
            name=body.name,
            scopes=tuple(body.scopes),
            expires_at=body.expires_at,
            key=idempotency_key(request),
        )
        return IssuedCredential(**credential_view(row).model_dump(), token=token)

    @routes.delete("/auth/credentials/{id}", status_code=204, openapi_extra=policy("admin"))
    def revoke_credential(id: UUID, principal: Annotated[Principal, Depends(admin)]) -> Response:
        context.auth.revoke_credential(principal, str(id))
        return Response(status_code=204)

    @routes.get("/auth/audit", response_model=AuditPage, openapi_extra=policy("admin"))
    def audit(
        principal: Annotated[Principal, Depends(admin)],
        since: AwareDatetime,
        until: AwareDatetime,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
        after: Annotated[str | None, Query(max_length=256)] = None,
    ) -> AuditPage:
        if not timedelta(0) < until - since <= timedelta(days=31):
            raise AuthError("invalid_time_range", 422)
        rows = context.auth.audit_entries(principal, limit + 1, decode(after), since, until)
        visible = rows[:limit]
        return AuditPage(
            items=list(visible),
            next_cursor=encode(visible[-1].occurred_at, visible[-1].id)
            if len(rows) > limit
            else None,
        )

    return routes
