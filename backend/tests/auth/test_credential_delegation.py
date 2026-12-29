"""A credential cannot extend its own access, and recovery ends every credential."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.storage.auth_tables import CredentialRow, IssueRow
from sqlalchemy import func, select

from .support import USERNAME, AuthContext

pytestmark = pytest.mark.integration
REPLACEMENT = "replacement-synthetic-password-for-auth-tests"


def administrator(auth: AuthContext, owner: Principal) -> Principal:
    """Authenticate with an administrative credential that expires in one hour."""
    _credential, token = auth.issue(
        owner, scopes=("admin", "observe:read"), expires_at=auth.clock() + timedelta(hours=1)
    )
    assert token is not None
    return auth.service.authenticate(f"Bearer {token}", None)


def stored(auth: AuthContext) -> tuple[int | None, int | None]:
    with auth.database.session() as session:
        return (
            session.scalar(select(func.count()).select_from(CredentialRow)),
            session.scalar(select(func.count()).select_from(IssueRow)),
        )


@pytest.mark.parametrize("lifetime", [None, timedelta(minutes=30), timedelta(days=30)])
def test_expiring_admin_credential_cannot_create_another_credential(
    auth: AuthContext, lifetime: timedelta | None
) -> None:
    owner, _cookie = auth.claim()
    operator = administrator(auth, owner)
    key = str(uuid4())
    with pytest.raises(AuthError, match="browser_session_required") as denied:
        auth.issue(operator, key=key, expires_at=auth.clock() + lifetime if lifetime else None)
    assert denied.value.status == 403
    assert stored(auth) == (1, 1)
    # The refused request reserves nothing. The owner can use the same key normally.
    created, token = auth.issue(owner, key=key)
    replayed, repeated = auth.issue(owner, key=key)
    assert token is not None and repeated is None and replayed.id == created.id


def test_admin_credential_keeps_the_other_administrative_operations(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    reader, reader_token = auth.issue(owner)
    operator = administrator(auth, owner)
    assert {row.id for row in auth.service.credentials(operator, 50, None)} == {
        reader.id,
        operator.id,
    }
    assert [row.id for row in auth.service.sessions(operator, 50, None)] == [owner.id]
    auth.service.revoke_credential(operator, reader.id)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(f"Bearer {reader_token}", None)


def test_recovery_revokes_every_api_credential_and_session(auth: AuthContext) -> None:
    owner, cookie = auth.claim()
    issued = [
        auth.issue(owner, scopes=("admin",)),
        auth.issue(owner, expires_at=auth.clock() + timedelta(days=365)),
    ]
    earlier, _token = auth.issue(owner)
    auth.service.revoke_credential(owner, earlier.id)
    earlier_revocation = auth.clock()
    principals = [auth.service.authenticate(f"Bearer {token}", None) for _, token in issued]
    auth.clock.instant += timedelta(minutes=1)
    auth.service.recover(REPLACEMENT)
    for principal, (credential, token) in zip(principals, issued, strict=True):
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.revalidate(principal)
        with pytest.raises(AuthError, match="authentication_required"):
            auth.service.authenticate(f"Bearer {token}", None)
        row = auth.repository.credential(id=credential.id)
        assert row is not None and row.revoked_at == auth.clock()
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(None, cookie)
    unchanged = auth.repository.credential(id=earlier.id)
    assert unchanged is not None and unchanged.revoked_at == earlier_revocation
    fresh, _cookie = auth.service.login(USERNAME, REPLACEMENT, "synthetic-after-recovery")
    _credential, token = auth.issue(fresh)
    assert token is not None
    assert auth.service.authenticate(f"Bearer {token}", None).kind == "credential"


def test_request_authenticated_before_recovery_cannot_add_a_credential_after_it(
    auth: AuthContext,
) -> None:
    owner, _cookie = auth.claim()
    key = str(uuid4())
    auth.issue(owner, key=key)
    auth.service.recover(REPLACEMENT)
    # A new request and an exact retry both reach storage with the earlier principal.
    for candidate in (str(uuid4()), key):
        with pytest.raises(AuthError, match="authentication_required"):
            auth.issue(owner, key=candidate)
    assert stored(auth) == (1, 0)
    assert all(row.revoked_at is not None for row in auth.repository.credentials())
