"""HTTP request and response contracts, with no persistence concerns."""

from datetime import datetime
from typing import Annotated, Literal

from bunnyui.domain.auth import AuditEntry
from bunnyui.domain.event_kinds import PublicEventKind
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Login(Input):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class Setup(Login):
    setup_token: Annotated[str, Field(min_length=1, max_length=256)]


class PasswordChange(Input):
    current_password: Annotated[str, Field(min_length=1, max_length=256)]
    new_password: Annotated[str, Field(min_length=1, max_length=256)]


class Identity(BaseModel):
    username: str
    permissions: list[str]
    session_id: str | None


class SetupStatus(BaseModel):
    claimed: bool


class Health(BaseModel):
    status: str


class Watch(Input):
    watched: bool


class CredentialInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")]
    scopes: Annotated[list[str], Field(min_length=1, max_length=8)]
    expires_at: AwareDatetime | None = None

    # JSON timestamps remain strings at the HTTP boundary, including in strict mode.
    model_config = ConfigDict(extra="forbid")


class SessionView(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    current: bool


class Sessions(BaseModel):
    items: list[SessionView]
    next_cursor: str | None


class CredentialView(BaseModel):
    id: str
    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class IssuedCredential(CredentialView):
    token: str | None


class Credentials(BaseModel):
    items: list[CredentialView]
    next_cursor: str | None


class AuditPage(BaseModel):
    items: list[AuditEntry]
    next_cursor: str | None


class PluginView(BaseModel):
    id: str
    version: str
    contract_version: int
    capabilities: list[str]
    required_permissions: list[str]
    lifecycle: list[str]
    configuration_schema: dict[str, object]
    kind: Literal["fixture_adapter", "configured_source_provider"] = "fixture_adapter"
    source_kind: str | None = None


class Plugins(BaseModel):
    items: list[PluginView]


class FieldError(BaseModel):
    field: str
    message: str


class Problem(BaseModel):
    status: int
    code: str
    detail: str
    request_id: str
    errors: list[FieldError]


class EventEnvelope(BaseModel):
    id: str
    type: PublicEventKind
    schema_version: Literal[1] = 1
    occurred_at: datetime
    data: dict[str, str | bool | int]


class StreamResync(BaseModel):
    reason: str


class StreamExpired(BaseModel):
    code: Literal["authentication_required"]
