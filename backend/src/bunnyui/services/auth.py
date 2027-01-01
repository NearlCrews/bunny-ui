"""Owner access and opaque credentials, independent of HTTP and SQL."""

import hmac
import json
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from bunnyui.domain.auth import (
    ALL_PERMISSIONS,
    AuditEntry,
    AuthError,
    Credential,
    Principal,
    Session,
    digest,
)
from bunnyui.ports.auth import AuthRepository, Passwords


def actor_id(principal: Principal) -> str:
    """Name a principal as `kind:id` in audit entries, request budgets, and request keys."""
    return f"{principal.kind}:{principal.id}"


def _session_token() -> str:
    return "ht_ses_" + secrets.token_urlsafe(32)


class AuthService:
    def __init__(
        self,
        repository: AuthRepository,
        passwords: Passwords,
        setup_digest: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self._passwords = passwords
        self._setup_digest = setup_digest
        self._clock = clock
        self._dummy_hash = passwords.hash(secrets.token_urlsafe(32))

    def claimed(self) -> bool:
        return self.repository.owner() is not None

    @staticmethod
    def validate_password(password: str) -> None:
        if not 12 <= len(password) <= 256:
            raise AuthError("invalid_password_length", 422)

    def setup(self, token: str, username: str, password: str) -> tuple[Principal, str]:
        self.validate_password(password)
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", username):
            raise AuthError("invalid_username", 422)
        if not hmac.compare_digest(digest(token), self._setup_digest):
            raise AuthError("invalid_setup_token")
        # The setup token is the proof here. Sign-in limits must not strand a claimed owner.
        normalized, session_token = username.lower(), _session_token()
        session = self.repository.claim_owner(
            normalized, self._passwords.hash(password), digest(session_token), self._clock()
        )
        return Principal(session.id, "session", normalized, ALL_PERMISSIONS), session_token

    def login(self, username: str, password: str, address: str) -> tuple[Principal, str]:
        now = self._clock()
        normalized = username.lower()
        attempt = self.repository.admit_login(digest(normalized), digest(address), now)
        if attempt is None:
            raise AuthError("rate_limited", 429, retry_after=900)
        owner = self.repository.owner()
        encoded = owner.password_hash if owner else self._dummy_hash
        verified = self._passwords.verify(encoded, password)
        if owner is None or owner.username != normalized or not verified:
            self.repository.audit("anonymous", "auth.login", "owner", "denied", now)
            raise AuthError("invalid_credentials")
        token = _session_token()
        rehashed = self._passwords.hash(password) if self._passwords.needs_rehash(encoded) else None
        session = self.repository.create_session(digest(token), now, encoded, rehashed, attempt)
        return Principal(session.id, "session", owner.username, ALL_PERMISSIONS), token

    def authenticate(self, authorization: str | None, cookie: str | None) -> Principal:
        if authorization is not None:
            parts = authorization.split()
            if (
                len(parts) != 2
                or parts[0].lower() != "bearer"
                or not parts[1].startswith("ht_api_")
            ):
                raise AuthError("authentication_required")
            credential = self.repository.credential(token_hash=digest(parts[1]))
            if credential is None:
                raise AuthError("authentication_required")
            principal = self._credential_principal(credential)
        else:
            if not cookie or not cookie.startswith("ht_ses_"):
                raise AuthError("authentication_required")
            session = self.repository.session(token_hash=digest(cookie))
            if session is None:
                raise AuthError("authentication_required")
            owner = self.repository.owner()
            if owner is None:
                raise AuthError("authentication_required")
            principal = Principal(session.id, "session", owner.username, ALL_PERMISSIONS)
        self.revalidate(principal, activity=True)
        if not self.repository.admit_request(actor_id(principal), self._clock()):
            raise AuthError("rate_limited", 429, retry_after=60)
        return principal

    def _credential_principal(self, credential: Credential) -> Principal:
        owner = self.repository.owner()
        if owner is None:
            raise AuthError("authentication_required")
        return Principal(credential.id, "credential", owner.username, frozenset(credential.scopes))

    def revalidate(self, principal: Principal, *, activity: bool = False) -> None:
        now = self._clock()
        if principal.kind == "session":
            check = self.repository.touch_session if activity else self.repository.valid_session
            valid = check(principal.id, now)
        else:
            check = (
                self.repository.touch_credential if activity else self.repository.valid_credential
            )
            valid = check(principal.id, now)
        if not valid:
            raise AuthError("authentication_required")

    def require_recent_sign_in(self, principal: Principal) -> None:
        if principal.kind != "session":
            raise AuthError("browser_session_required", 403)
        self.revalidate(principal)
        session = self.repository.session(id=principal.id)
        now = self._clock()
        if session is None or not now - timedelta(minutes=15) < session.created_at <= now:
            raise AuthError("recent_sign_in_required")

    def standing(self, actor: str) -> Principal:
        """Return what an earlier caller may do now, for work that continues without them."""
        kind, _, id = actor.partition(":")
        if kind == "credential":
            credential = self.repository.credential(id=id)
            if credential is None:
                raise AuthError("authentication_required")
            principal = self._credential_principal(credential)
        else:
            owner = self.repository.owner()
            if kind != "session" or owner is None:
                raise AuthError("authentication_required")
            principal = Principal(id, "session", owner.username, ALL_PERMISSIONS)
        self.revalidate(principal)
        return principal

    def issue_credential(
        self,
        principal: Principal,
        *,
        name: str,
        scopes: tuple[str, ...],
        expires_at: datetime | None,
        key: str,
    ) -> tuple[Credential, str | None]:
        """Issue an API credential for a signed-in owner, returning its token only once.

        A credential cannot issue another one. Its own expiry and revocation would
        otherwise not limit the access that it handed on.
        """
        self.require(principal, "admin")
        if principal.kind != "session":
            raise AuthError("browser_session_required", 403)
        if not scopes or set(scopes) - ALL_PERMISSIONS or len(scopes) != len(set(scopes)):
            raise AuthError("invalid_scopes", 422)
        if set(scopes) - principal.permissions:
            raise AuthError("permission_denied", 403)
        now = self._clock()
        if expires_at is not None and expires_at <= now:
            raise AuthError("invalid_expiry", 422)
        token = "ht_api_" + secrets.token_urlsafe(32)
        fingerprint = digest(
            json.dumps(
                {
                    "name": name,
                    "scopes": sorted(scopes),
                    "expires_at": expires_at.isoformat() if expires_at else None,
                },
                sort_keys=True,
            )
        )
        credential, duplicate = self.repository.issue_credential(
            actor=actor_id(principal),
            key=key,
            fingerprint=fingerprint,
            token_hash=digest(token),
            name=name,
            scopes=tuple(sorted(scopes)),
            expires_at=expires_at,
            now=now,
        )
        return credential, None if duplicate else token

    @staticmethod
    def require(principal: Principal, permission: str) -> None:
        if permission not in principal.permissions:
            raise AuthError("permission_denied", 403)

    def sessions(
        self, principal: Principal, limit: int, before: tuple[datetime, str] | None
    ) -> tuple[Session, ...]:
        self.require(principal, "admin")
        return self.repository.sessions(limit, before)

    def credentials(
        self, principal: Principal, limit: int, before: tuple[datetime, str] | None
    ) -> tuple[Credential, ...]:
        self.require(principal, "admin")
        return self.repository.credentials(limit, before)

    def audit_entries(
        self,
        principal: Principal,
        limit: int,
        before: tuple[datetime, str] | None,
        since: datetime,
        until: datetime,
    ) -> tuple[AuditEntry, ...]:
        self.require(principal, "admin")
        return self.repository.audit_entries(limit, before, since, until)

    def revoke_session(self, principal: Principal, id: str) -> None:
        self.require(principal, "admin")
        self.repository.revoke_session(id, actor_id(principal), self._clock())

    def revoke_credential(self, principal: Principal, id: str) -> None:
        self.require(principal, "admin")
        self.repository.revoke_credential(id, actor_id(principal), self._clock())

    def logout(self, principal: Principal) -> None:
        if principal.kind != "session":
            raise AuthError("permission_denied", 403)
        self.repository.revoke_session(principal.id, actor_id(principal), self._clock())

    def change_password(self, principal: Principal, current: str, new: str, address: str) -> None:
        """Replace the owner password, and sign out every other browser.

        A wrong current password counts like a failed sign-in, so an unattended browser is
        no way around those limits. API credentials keep working.
        """
        if principal.kind != "session":
            raise AuthError("browser_session_required", 403)
        self.validate_password(new)
        now = self._clock()
        attempt = self.repository.admit_login(digest(principal.username), digest(address), now)
        if attempt is None:
            raise AuthError("rate_limited", 429, retry_after=900)
        owner = self.repository.owner()
        if owner is None or not self._passwords.verify(owner.password_hash, current):
            self.repository.audit(
                actor_id(principal), "auth.password.change", "owner", "denied", now
            )
            raise AuthError("current_password_incorrect", 422)
        self.repository.change_password(
            principal.id, owner.password_hash, self._passwords.hash(new), now, attempt
        )

    def recover(self, password: str) -> None:
        """Replace the owner password, and revoke every session and API credential."""
        self.validate_password(password)
        self.repository.recover(self._passwords.hash(password), self._clock())

    def restore_revoke(self) -> None:
        self.repository.revoke_all(self._clock())
