"""Authentication persistence and password-library ports."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from bunnyui.domain.auth import AuditEntry, Credential, Owner, Session


class Passwords(Protocol):
    def hash(self, password: str) -> str: ...
    def verify(self, encoded: str, password: str) -> bool: ...
    def needs_rehash(self, encoded: str) -> bool: ...


@dataclass(frozen=True)
class LoginAttempt:
    """One reserved sign-in attempt, identified by the rate windows that counted it.

    Reserving before password verification bounds concurrent guesses. Only the
    windows named here can be credited back, never a later window or a bucket
    that recovery cleared.
    """

    # The key and the window of each bucket that counted the attempt, in their lock order.
    slots: tuple[tuple[str, datetime], ...]


class AuthRepository(Protocol):
    def owner(self) -> Owner | None: ...
    def claim_owner(
        self, username: str, password_hash: str, token_hash: str, now: datetime
    ) -> Session: ...
    def admit_login(self, account: str, address: str, now: datetime) -> LoginAttempt | None: ...
    def admit_request(self, actor: str, now: datetime) -> bool: ...
    def create_session(
        self,
        token_hash: str,
        now: datetime,
        expected_hash: str,
        rehashed: str | None,
        attempt: LoginAttempt | None = None,
    ) -> Session: ...
    def session(
        self, *, token_hash: str | None = None, id: str | None = None
    ) -> Session | None: ...
    def touch_session(self, id: str, now: datetime) -> bool: ...
    def valid_session(self, id: str, now: datetime) -> bool: ...
    def sessions(
        self, limit: int = 50, before: tuple[datetime, str] | None = None
    ) -> tuple[Session, ...]: ...
    def revoke_session(self, id: str, actor: str, now: datetime) -> None: ...
    def credential(
        self, *, token_hash: str | None = None, id: str | None = None
    ) -> Credential | None: ...
    def touch_credential(self, id: str, now: datetime) -> bool: ...
    def valid_credential(self, id: str, now: datetime) -> bool: ...
    def credentials(
        self, limit: int = 50, before: tuple[datetime, str] | None = None
    ) -> tuple[Credential, ...]: ...
    def issue_credential(
        self,
        *,
        actor: str,
        key: str,
        fingerprint: str,
        token_hash: str,
        name: str,
        scopes: tuple[str, ...],
        expires_at: datetime | None,
        now: datetime,
    ) -> tuple[Credential, bool]: ...
    def revoke_credential(self, id: str, actor: str, now: datetime) -> None: ...
    def audit(self, actor: str, action: str, target: str, result: str, now: datetime) -> None: ...
    def audit_entries(
        self,
        limit: int = 100,
        before: tuple[datetime, str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[AuditEntry, ...]: ...
    def change_password(
        self,
        session_id: str,
        expected_hash: str,
        password_hash: str,
        now: datetime,
        attempt: LoginAttempt,
    ) -> None: ...
    def recover(self, password_hash: str, now: datetime) -> None: ...
    def revoke_all(self, now: datetime) -> None: ...
