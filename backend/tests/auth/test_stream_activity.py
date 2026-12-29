"""A quiet event subscription must not manufacture user activity."""

from datetime import timedelta

import pytest
from bunnyui.domain.auth import AuthError

from .support import AuthContext

pytestmark = pytest.mark.integration


def test_stream_validation_does_not_extend_idle_session(auth: AuthContext) -> None:
    principal, _ = auth.claim()
    initial = auth.repository.session(id=principal.id)
    assert initial is not None
    auth.clock.instant += timedelta(days=29)
    auth.service.revalidate(principal)
    assert auth.repository.session(id=principal.id) == initial
    auth.clock.instant += timedelta(days=1)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.revalidate(principal)


def test_stream_validation_does_not_change_credential_last_used(auth: AuthContext) -> None:
    owner, _ = auth.claim()
    row, token = auth.issue(owner)
    principal = auth.service.authenticate(f"Bearer {token}", None)
    initial = auth.repository.credential(id=row.id)
    assert initial is not None
    auth.clock.instant += timedelta(days=1)
    auth.service.revalidate(principal)
    assert auth.repository.credential(id=row.id) == initial
    auth.repository.revoke_credential(row.id, owner.id, auth.clock.instant)
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.revalidate(principal)
