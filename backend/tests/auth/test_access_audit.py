"""Audit entries name the acting session or credential in one consistent format."""

import pytest

from .support import PASSWORD, USERNAME, AuthContext

pytestmark = pytest.mark.integration


def test_access_changes_name_the_acting_session_or_credential(auth: AuthContext) -> None:
    owner, _cookie = auth.claim()
    second, _cookie = auth.service.login(USERNAME, PASSWORD, "synthetic-second-browser")
    credential, token = auth.issue(owner, scopes=("admin",))
    assert token is not None
    operator = auth.service.authenticate(f"Bearer {token}", None)
    assert operator.id == credential.id
    auth.service.revoke_session(operator, second.id)
    auth.service.revoke_credential(owner, credential.id)
    auth.service.logout(owner)
    entries = {
        (entry.actor_id, entry.action, entry.target_id) for entry in auth.repository.audit_entries()
    }
    assert entries == {
        ("setup", "auth.setup", "owner"),
        (f"session:{owner.id}", "auth.login", "owner"),
        (f"session:{second.id}", "auth.login", "owner"),
        (f"session:{owner.id}", "auth.credential.create", credential.id),
        (f"credential:{credential.id}", "auth.session.revoke", second.id),
        (f"session:{owner.id}", "auth.credential.revoke", credential.id),
        (f"session:{owner.id}", "auth.session.revoke", owner.id),
    }
