"""The first claim creates the owner and a working session together, or changes nothing."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.auth import AuthError, digest
from bunnyui.storage.auth_tables import OwnerRow, SessionRow
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .support import PASSWORD, SETUP_TOKEN, USERNAME, AuthContext

pytestmark = pytest.mark.integration


def test_exhausted_sign_in_limits_do_not_strand_a_valid_claim(auth: AuthContext) -> None:
    for _index in range(10):
        with pytest.raises(AuthError, match="invalid_credentials"):
            auth.service.login(USERNAME, PASSWORD, "synthetic-lan-host")
    with pytest.raises(AuthError, match="rate_limited"):
        auth.service.login(USERNAME, PASSWORD, "synthetic-lan-host")
    principal, cookie = auth.service.setup(SETUP_TOKEN, USERNAME.upper(), PASSWORD)
    assert principal.username == USERNAME and cookie.startswith("ht_ses_")
    assert auth.service.authenticate(None, cookie) == principal
    with auth.database.session() as session:
        assert session.scalar(select(func.count()).select_from(OwnerRow)) == 1
        assert session.scalar(select(func.count()).select_from(SessionRow)) == 1
    completed = {
        (entry.actor_id, entry.action)
        for entry in auth.repository.audit_entries()
        if entry.result == "completed"
    }
    assert completed == {("setup", "auth.setup"), (f"session:{principal.id}", "auth.login")}


def test_failed_first_session_rolls_back_the_owner_claim(
    auth: AuthContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def repeated(_length: int) -> str:
        return "synthetic-repeated-session-token"

    # A colliding token hash makes PostgreSQL reject the session after the owner insert.
    with auth.database.session() as session:
        session.add(
            SessionRow(
                id=str(uuid4()),
                token_hash=digest("ht_ses_" + repeated(32)),
                created_at=auth.clock(),
                last_seen_at=auth.clock(),
                expires_at=auth.clock() + timedelta(days=1),
            )
        )
    with monkeypatch.context() as patched:
        patched.setattr("bunnyui.services.auth.secrets.token_urlsafe", repeated)
        with pytest.raises(IntegrityError):
            auth.claim()
    assert not auth.service.claimed()
    assert auth.repository.audit_entries() == ()
    assert len(auth.repository.sessions()) == 1
    principal, cookie = auth.claim()
    assert auth.service.authenticate(None, cookie) == principal
