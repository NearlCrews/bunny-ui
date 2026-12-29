"""Credential issuance, atomic idempotency, audit, and bounded requests."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from bunnyui.domain.auth import AuthError, Credential, digest
from bunnyui.storage.auth_tables import CredentialRow, IssueRow
from sqlalchemy import func, select

from .support import PASSWORD, SETUP_TOKEN, USERNAME, AuthContext

pytestmark = pytest.mark.integration


def test_concurrent_duplicate_issuance_returns_the_secret_once(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    key, barrier = str(uuid4()), Barrier(4)

    def issue(_index: int) -> tuple[Credential, str | None]:
        barrier.wait(timeout=5)
        return auth.issue(owner, key=key)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(issue, range(4)))
    assert len({credential.id for credential, _token in results}) == 1
    assert sum(token is not None for _credential, token in results) == 1
    replayed, replayed_token = auth.issue(owner, key=key)
    assert replayed.id == results[0][0].id and replayed_token is None
    with auth.database.session() as session:
        assert session.scalar(select(func.count()).select_from(CredentialRow)) == 1
        assert session.scalar(select(func.count()).select_from(IssueRow)) == 1


def test_changed_body_conflicts_without_creating_a_second_credential(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    key = str(uuid4())
    first, token = auth.issue(owner, key=key)
    assert token is not None
    with pytest.raises(AuthError, match="idempotency_conflict") as conflict:
        auth.issue(owner, key=key, name="Changed name")
    assert conflict.value.status == 409
    replayed, repeated_token = auth.issue(owner, key=key)
    assert replayed.id == first.id and repeated_token is None
    assert len(auth.repository.credentials()) == 1


def test_scope_order_is_not_a_changed_idempotent_body(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    key = str(uuid4())
    first, token = auth.issue(owner, key=key, scopes=("observe:read", "messages:read"))
    assert token is not None
    same, token = auth.issue(owner, key=key, scopes=("messages:read", "observe:read"))
    assert same.id == first.id and token is None


def test_expired_idempotency_record_can_create_a_new_credential(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    key = str(uuid4())
    first, token = auth.issue(owner, key=key)
    assert token is not None
    auth.clock.instant += timedelta(hours=24, seconds=1)
    next_credential, token = auth.issue(owner, key=key)
    assert next_credential.id != first.id and token is not None


@pytest.mark.parametrize("scopes", [(), ("invented:scope",), ("observe:read", "observe:read")])
def test_invalid_scopes_are_rejected_before_storage(
    auth: AuthContext, scopes: tuple[str, ...]
) -> None:
    owner, _cookie = auth.claim()
    with pytest.raises(AuthError, match="invalid_scopes") as failure:
        auth.issue(owner, scopes=scopes)
    assert failure.value.status == 422
    assert auth.repository.credentials() == ()


def test_past_or_present_credential_expiry_is_rejected(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    for instant in (auth.clock(), auth.clock() - timedelta(seconds=1)):
        with pytest.raises(AuthError, match="invalid_expiry"):
            auth.issue(owner, expires_at=instant)
    assert auth.repository.credentials() == ()


def test_account_and_address_login_limits_have_separate_windows(auth: AuthContext) -> None:
    account, address = digest("synthetic-account"), digest("synthetic-address")
    assert all(auth.repository.admit_login(account, address, auth.clock()) for _ in range(10))
    assert not auth.repository.admit_login(account, address, auth.clock())
    assert auth.repository.admit_login(account, digest("another-address"), auth.clock())
    assert all(
        auth.repository.admit_login(digest(f"account-{i}"), address, auth.clock())
        for i in range(20)
    )
    assert not auth.repository.admit_login(digest("another-account"), address, auth.clock())
    auth.clock.instant += timedelta(minutes=15)
    assert auth.repository.admit_login(account, address, auth.clock())


def test_concurrent_request_budget_does_not_lose_increments(auth: AuthContext) -> None:
    actor = "credential:synthetic-budget"

    def admit(_index: int) -> bool:
        return auth.repository.admit_request(actor, auth.clock())

    with ThreadPoolExecutor(max_workers=4) as pool:
        admitted = tuple(pool.map(admit, range(260)))
    assert sum(admitted) == 240
    auth.clock.instant += timedelta(minutes=1)
    assert auth.repository.admit_request(actor, auth.clock())


def test_authentication_enforces_the_persisted_request_budget(auth: AuthContext) -> None:
    owner, cookie = auth.claim()
    for _index in range(240):
        assert auth.repository.admit_request(f"session:{owner.id}", auth.clock())
    with pytest.raises(AuthError, match="rate_limited") as failure:
        auth.service.authenticate(None, cookie)
    assert failure.value.status == 429 and failure.value.retry_after == 60


def test_failed_logins_return_generic_errors_then_rate_limit(auth: AuthContext) -> None:
    auth.claim()
    for _index in range(10):
        with pytest.raises(AuthError, match="invalid_credentials"):
            auth.service.login("missing-synthetic-user", PASSWORD, "synthetic-signin-client")
    with pytest.raises(AuthError, match="rate_limited") as failure:
        auth.service.login("missing-synthetic-user", PASSWORD, "synthetic-signin-client")
    assert failure.value.status == 429 and failure.value.retry_after == 900


def test_audit_records_actions_without_passwords_tokens_or_message_content(
    auth: AuthContext,
) -> None:
    owner, cookie = auth.claim()
    credential, token = auth.issue(owner)
    assert token is not None
    with pytest.raises(AuthError):
        auth.service.login(USERNAME, "incorrect-synthetic-password", "synthetic-address")
    auth.repository.revoke_credential(credential.id, owner.id, auth.clock())
    auth.repository.revoke_session(owner.id, owner.id, auth.clock())
    auth.service.recover("replacement-synthetic-password-for-auth-tests")
    entries = auth.repository.audit_entries()
    actions = {(entry.action, entry.result) for entry in entries}
    assert {
        ("auth.setup", "completed"),
        ("auth.login", "completed"),
        ("auth.login", "denied"),
        ("auth.credential.create", "completed"),
        ("auth.credential.revoke", "completed"),
        ("auth.session.revoke", "completed"),
        ("auth.recover", "completed"),
    } <= actions
    output = repr([asdict(entry) for entry in entries])
    if any(
        secret in output
        for secret in (PASSWORD, SETUP_TOKEN, cookie, token, "incorrect-synthetic-password")
    ):
        pytest.fail("An audit entry contained a raw fixture secret", pytrace=False)
