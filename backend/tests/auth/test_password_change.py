"""A signed-in owner replaces the password without a way around the sign-in limits."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from bunnyui.domain.auth import AuthError, digest
from bunnyui.storage.auth_tables import OwnerRow, RateRow

from .support import PASSWORD, USERNAME, AuthContext

pytestmark = pytest.mark.integration
ADDRESS = "synthetic-sign-in-address"
WRONG = "incorrect-synthetic-password"
NEW = "another-synthetic-password-for-auth-tests"


def actions(auth: AuthContext) -> list[tuple[str, str, str]]:
    return [
        (item.actor_id, item.action, item.result)
        for item in auth.repository.audit_entries()
        if item.action == "auth.password.change"
    ]


def test_a_new_password_signs_out_every_other_browser(auth: AuthContext) -> None:
    principal, cookie = auth.claim()
    _other, other_cookie = auth.service.login(USERNAME, PASSWORD, ADDRESS)
    _credential, token = auth.issue(principal)
    auth.service.change_password(principal, PASSWORD, NEW, ADDRESS)
    assert auth.service.authenticate(None, cookie) == principal
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.authenticate(None, other_cookie)
    # A program holds its own key, which the page lists beside the browsers.
    assert auth.service.authenticate(f"Bearer {token}", None).kind == "credential"
    with pytest.raises(AuthError, match="invalid_credentials"):
        auth.service.login(USERNAME, PASSWORD, ADDRESS)
    auth.service.login(USERNAME, NEW, ADDRESS)
    assert actions(auth) == [(f"session:{principal.id}", "auth.password.change", "completed")]


def test_a_wrong_current_password_changes_nothing_and_counts(auth: AuthContext) -> None:
    principal, _cookie = auth.claim()
    for _index in range(10):
        with pytest.raises(AuthError, match="current_password_incorrect"):
            auth.service.change_password(principal, WRONG, NEW, ADDRESS)
    with pytest.raises(AuthError, match="rate_limited") as limited:
        auth.service.change_password(principal, PASSWORD, NEW, ADDRESS)
    assert limited.value.retry_after == 900
    # The two ways to guess share one limit.
    with pytest.raises(AuthError, match="rate_limited"):
        auth.service.login(USERNAME, PASSWORD, ADDRESS)
    auth.service.login(USERNAME, PASSWORD, "synthetic-other-address")
    assert set(actions(auth)) == {(f"session:{principal.id}", "auth.password.change", "denied")}


def test_a_successful_change_returns_its_attempt(auth: AuthContext) -> None:
    principal, _cookie = auth.claim()
    auth.service.change_password(principal, PASSWORD, NEW, ADDRESS)
    with auth.database.session() as session:
        row = session.get(RateRow, f"pair:{digest(USERNAME)}:{digest(ADDRESS)}")
        assert row is not None and row.count == 0


@pytest.mark.parametrize("password", ["eleven-char", "x" * 257])
def test_a_new_password_has_the_length_of_the_first_one(auth: AuthContext, password: str) -> None:
    principal, _cookie = auth.claim()
    with pytest.raises(AuthError, match="invalid_password_length"):
        auth.service.change_password(principal, PASSWORD, password, ADDRESS)


def test_an_api_credential_cannot_change_the_password(auth: AuthContext) -> None:
    principal, _cookie = auth.claim()
    _credential, token = auth.issue(principal, scopes=("admin", "observe:read"))
    caller = auth.service.authenticate(f"Bearer {token}", None)
    with pytest.raises(AuthError, match="browser_session_required"):
        auth.service.change_password(caller, PASSWORD, NEW, ADDRESS)
    auth.service.login(USERNAME, PASSWORD, ADDRESS)


def test_a_browser_that_was_signed_out_meanwhile_changes_nothing(auth: AuthContext) -> None:
    principal, _cookie = auth.claim()
    auth.repository.revoke_session(principal.id, "test", auth.clock())
    with pytest.raises(AuthError, match="authentication_required"):
        auth.service.change_password(principal, PASSWORD, NEW, ADDRESS)
    auth.service.login(USERNAME, PASSWORD, ADDRESS)


def test_only_one_of_two_changes_at_once_wins(auth: AuthContext) -> None:
    principal, _cookie = auth.claim()
    second, _other = auth.service.login(USERNAME, PASSWORD, ADDRESS)
    barrier = Barrier(2)

    def change(index: int) -> str:
        barrier.wait(timeout=10)
        try:
            auth.service.change_password(
                (principal, second)[index], PASSWORD, f"{NEW}-{index}", ADDRESS
            )
        except AuthError as error:
            return error.code
        return "changed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(change, range(2)))
    assert outcomes.count("changed") == 1
    winner = outcomes.index("changed")
    auth.service.login(USERNAME, f"{NEW}-{winner}", ADDRESS)
    with auth.database.session() as session:
        owner = session.get(OwnerRow, 1)
        assert owner is not None and NEW not in owner.password_hash
