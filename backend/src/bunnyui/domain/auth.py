"""Authentication facts without framework or persistence dependencies."""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal


class Permission(StrEnum):
    OBSERVE = "observe:read"
    MESSAGES_READ = "messages:read"
    MESSAGES_SEND = "messages:send"
    RADIO = "radio:command"
    RULES = "rules:manage"
    ANALYSIS = "analysis:use"
    CLOUD = "analysis:cloud"
    ADMIN = "admin"


ALL_PERMISSIONS = frozenset(permission.value for permission in Permission)


class AuthError(Exception):
    def __init__(self, code: str, status: int = 401, *, retry_after: int | None = None) -> None:
        self.code = code
        self.status = status
        self.retry_after = retry_after
        super().__init__(code)


@dataclass(frozen=True)
class Owner:
    username: str
    password_hash: str


@dataclass(frozen=True)
class Session:
    id: str
    token_hash: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True)
class Credential:
    id: str
    token_hash: str
    name: str
    scopes: tuple[str, ...]
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True)
class Principal:
    id: str
    kind: Literal["session", "credential"]
    username: str
    permissions: frozenset[str]


@dataclass(frozen=True)
class AuditEntry:
    id: str
    occurred_at: datetime
    actor_id: str
    action: str
    target_id: str
    result: str


def require_permissions(principal: Principal, *permissions: str) -> None:
    if not principal.permissions.issuperset(permissions):
        raise AuthError("permission_denied", 403)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
