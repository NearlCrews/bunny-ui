"""Owner and opaque-session behavior against an isolated PostgreSQL schema."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from bunnyui.domain.auth import ALL_PERMISSIONS, AuthError, Principal, digest
from bunnyui.storage.auth_tables import CredentialRow, OwnerRow, SessionRow
from sqlalchemy import func, select

from .support import PASSWORD, SETUP_TOKEN, USERNAME, AuthContext

pytestmark = pytest.mark.integration


def test_bad_setup_token_cannot_claim_or_create_a_session(auth: AuthContext) -> None:
    with pytest.raises(AuthError, match="invalid_setup_token"):
        auth.service.setup("incorrect-synthetic-token", USERNAME, PASSWORD)
    assert not auth.service.claimed()
    assert auth.repository.sessions() == ()
    principal, cookie = auth.claim()
    assert principal.username == USERNAME
    assert auth.service.authenticate(None, cookie) == principal


def test_concurrent_setup_creates_exactly_one_owner_and_one_session(auth: AuthContext) -> None:
    barrier = Barrier(2)

    def setup(index: int) -> tuple[str, Principal | None]:
        barrier.wait(timeout=5)
        try:
            principal, _cookie = auth.service.setup(SETUP_TOKEN, f"owner-{index}", PASSWORD)
        except AuthError as error:
            return error.code, None
        return "claimed", principal

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(setup, (1, 2)))
    assert sorted(code for code, _principal in outcomes) == ["claimed", "setup_complete"]
    winner = next(principal for code, principal in outcomes if code == "claimed")
    assert winner is not None
    owner = auth.repository.owner()
    assert owner is not None and owner.username == winner.username
    with auth.database.session() as session:
        assert session.scalar(select(func.count()).select_from(OwnerRow)) == 1
        assert session.scalar(select(func.count()).select_from(SessionRow)) == 1
    assert sum(item.action == "auth.setup" for item in auth.repository.audit_entries()) == 1


def test_passwords_and_opaque_tokens_are_hashed_in_storage(auth: AuthContext) -> None:
    principal, cookie = auth.claim()
    credential, token = auth.issue(principal)
    assert token is not None
    with auth.database.session() as session:
        owner = session.get(OwnerRow, 1)
        stored_session = session.get(SessionRow, principal.id)
        stored_credential = session.get(CredentialRow, credential.id)
        assert owner is not None and stored_session is not None and stored_credential is not None
        assert owner.password_hash.startswith("$argon2id$")
        assert auth.passwords.verify(owner.password_hash, PASSWORD)
        assert stored_session.token_hash == digest(cookie)
        assert stored_credential.token_hash == digest(token)
        stored = json.dumps(
            [owner.password_hash, stored_session.token_hash, stored_credential.token_hash]
        )
    if any(secret in stored for secret in (PASSWORD, cookie, token, SETUP_TOKEN)):
        pytest.fail("Authentication storage contained a raw fixture secret", pytrace=False)


@pytest.mark.parametrize(
    "authorization",
    ["", "Basic invalid", "Bearer invalid", "Bearer ht_api_missing", "Bearer ht_api_missing extra"],
)
def test_authorization_header_never_falls_back_to_valid_cookie(
    auth: AuthContext,
    authorization: str,
) -> None:
    _principal, cookie = auth.claim()
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(authorization, cookie)
    assert auth.service.authenticate(None, cookie).kind == "session"


def test_valid_bearer_principal_keeps_only_its_scopes_despite_owner_cookie(
    auth: AuthContext,
) -> None:
    owner, cookie = auth.claim()
    credential, token = auth.issue(owner)
    assert token is not None
    principal = auth.service.authenticate(f"Bearer {token}", cookie)
    assert principal.id == credential.id and principal.kind == "credential"
    assert principal.permissions == frozenset({"observe:read"})
    assert principal.permissions != ALL_PERMISSIONS
    with pytest.raises(AuthError, match="permission_denied") as denied:
        auth.issue(principal, scopes=("observe:read", "admin"))
    assert denied.value.status == 403


@pytest.mark.parametrize("idle_days,allowed", [(29, True), (30, False)])
def test_idle_session_boundary(auth: AuthContext, idle_days: int, allowed: bool) -> None:
    principal, cookie = auth.claim()
    auth.clock.instant += timedelta(days=idle_days)
    if allowed:
        assert auth.service.authenticate(None, cookie) == principal
    else:
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.authenticate(None, cookie)


def test_active_sessions_still_reach_the_absolute_expiry(auth: AuthContext) -> None:
    principal, cookie = auth.claim()
    for days in (29, 29, 29):
        auth.clock.instant += timedelta(days=days)
        assert auth.service.authenticate(None, cookie) == principal
    auth.clock.instant += timedelta(days=3)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(None, cookie)


def test_recovery_revokes_all_sessions_and_rejects_old_password(auth: AuthContext) -> None:
    first, first_cookie = auth.claim()
    second, second_cookie = auth.service.login(USERNAME, PASSWORD, "fixture-second-browser")
    replacement = "replacement-synthetic-password-for-auth-tests"
    auth.service.recover(replacement)
    for principal, cookie in ((first, first_cookie), (second, second_cookie)):
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.authenticate(None, cookie)
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.revalidate(principal)
    with pytest.raises(AuthError, match="invalid_credentials"):
        auth.service.login(USERNAME, PASSWORD, "fixture-after-recovery")
    _principal, fresh_cookie = auth.service.login(USERNAME, replacement, "fixture-after-recovery")
    assert auth.service.authenticate(None, fresh_cookie).username == USERNAME


def test_recovery_fences_a_login_verified_against_the_old_password(auth: AuthContext) -> None:
    auth.claim()
    owner = auth.repository.owner()
    assert owner is not None
    auth.service.recover("replacement-synthetic-password-for-auth-tests")
    before = len(auth.repository.sessions())
    with pytest.raises(AuthError, match="invalid_credentials"):
        auth.repository.create_session(
            digest("synthetic-late-cookie"), auth.clock(), owner.password_hash, None
        )
    assert len(auth.repository.sessions()) == before


def test_session_and_credential_revocation_invalidate_existing_principals(
    auth: AuthContext,
) -> None:
    owner, cookie = auth.claim()
    credential, token = auth.issue(owner)
    assert token is not None
    credential_principal = auth.service.authenticate(f"Bearer {token}", None)
    auth.repository.revoke_session(owner.id, owner.id, auth.clock())
    auth.repository.revoke_credential(credential.id, owner.id, auth.clock())
    for principal in (owner, credential_principal):
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.revalidate(principal)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(None, cookie)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(f"Bearer {token}", None)


def test_credential_expiry_is_enforced_at_the_exact_boundary(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    _credential, token = auth.issue(owner, expires_at=auth.clock() + timedelta(minutes=5))
    assert token is not None
    principal = auth.service.authenticate(f"Bearer {token}", None)
    auth.clock.instant += timedelta(minutes=5)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.revalidate(principal)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(f"Bearer {token}", None)


def test_restore_revokes_sessions_credentials_and_replay_tokens(auth: AuthContext) -> None:
    owner, cookie = auth.claim()
    credential, token = auth.issue(owner)
    assert token is not None
    auth.service.restore_revoke()
    for authorization, candidate_cookie in ((None, cookie), (f"Bearer {token}", None)):
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.authenticate(authorization, candidate_cookie)
    revoked = auth.repository.credential(id=credential.id)
    assert revoked is not None and revoked.revoked_at is not None
