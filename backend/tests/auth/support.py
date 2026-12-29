"""Synthetic test identities, an injected clock, and small service helpers."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from bunnyui.domain.auth import Credential, Principal
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.database import Database

SETUP_TOKEN = "synthetic-setup-token-for-auth-tests"
PASSWORD = "synthetic-owner-password-for-auth-tests"
USERNAME = "fixture-owner"


@dataclass
class Clock:
    instant: datetime = datetime(2026, 12, 23, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.instant


@dataclass
class AuthContext:
    service: AuthService
    repository: PostgresAuthRepository
    database: Database
    passwords: Argon2Passwords
    clock: Clock

    def claim(self) -> tuple[Principal, str]:
        return self.service.setup(SETUP_TOKEN, USERNAME, PASSWORD)

    def issue(
        self,
        principal: Principal,
        *,
        expires_at: datetime | None = None,
        name: str = "Fixture reader",
        scopes: tuple[str, ...] = ("observe:read",),
        key: str | None = None,
    ) -> tuple[Credential, str | None]:
        return self.service.issue_credential(
            principal, name=name, scopes=scopes, expires_at=expires_at, key=key or str(uuid4())
        )
