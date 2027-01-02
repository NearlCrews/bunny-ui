"""Sign-in limits count failures exactly, including concurrent and recovered attempts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from bunnyui.domain.auth import AuthError, digest
from bunnyui.storage.auth_tables import RateRow
from sqlalchemy import event, select

from .support import PASSWORD, USERNAME, AuthContext

pytestmark = pytest.mark.integration
ADDRESS = "synthetic-sign-in-address"
WRONG = "incorrect-synthetic-password"
ACCOUNT_KEY = "account:" + digest(USERNAME)
ADDRESS_KEY = "address:" + digest(ADDRESS)
PAIR_KEY = f"pair:{digest(USERNAME)}:{digest(ADDRESS)}"


def counts(auth: AuthContext) -> dict[str, int]:
    with auth.database.session() as session:
        return {row.key: row.count for row in session.scalars(select(RateRow))}


def fail(auth: AuthContext, address: str = ADDRESS) -> None:
    with pytest.raises(AuthError, match="invalid_credentials"):
        auth.service.login(USERNAME, WRONG, address)


def test_another_host_cannot_lock_the_owner_out(auth: AuthContext) -> None:
    auth.claim()
    other = "synthetic-other-host"
    for _index in range(10):
        fail(auth, other)
    for _index in range(40):
        with pytest.raises(AuthError, match="rate_limited"):
            auth.service.login(USERNAME, PASSWORD, other)
    # A refused attempt counts nowhere, so the other host cannot use up the shared ceiling.
    assert counts(auth)[ACCOUNT_KEY] == 10
    principal, cookie = auth.service.login(USERNAME, PASSWORD, ADDRESS)
    assert auth.service.authenticate(None, cookie) == principal


def test_the_account_has_a_ceiling_across_all_addresses(auth: AuthContext) -> None:
    account = digest(USERNAME)
    for host in range(30):
        for _index in range(10):
            assert auth.repository.admit_login(account, digest(f"host-{host}"), auth.clock())
    assert auth.repository.admit_login(account, digest(ADDRESS), auth.clock()) is None
    found = counts(auth)
    assert found[ACCOUNT_KEY] == 300
    # No password was checked, so the refusal is not a failed sign-in from this address.
    assert (found[ADDRESS_KEY], found[PAIR_KEY]) == (0, 0)
    auth.clock.instant += timedelta(minutes=15)
    assert auth.repository.admit_login(account, digest(ADDRESS), auth.clock())


def test_attempts_with_new_names_do_not_grow_the_table(auth: AuthContext) -> None:
    sizes: list[int] = []
    for window in range(4):
        for name in range(8):
            with pytest.raises(AuthError, match="invalid_credentials"):
                auth.service.login(f"made-up-{window}-{name}", WRONG, ADDRESS)
        sizes.append(len(counts(auth)))
        auth.clock.instant += timedelta(seconds=901)
    assert len(set(sizes)) == 1


def test_successful_sign_ins_leave_the_failure_budget_intact(auth: AuthContext) -> None:
    auth.claim()
    for _index in range(12):
        auth.service.login(USERNAME, PASSWORD, ADDRESS)
    assert counts(auth) == {ACCOUNT_KEY: 0, ADDRESS_KEY: 0, PAIR_KEY: 0}
    for _index in range(10):
        fail(auth)
    with pytest.raises(AuthError, match="rate_limited") as limited:
        auth.service.login(USERNAME, PASSWORD, ADDRESS)
    assert limited.value.status == 429 and limited.value.retry_after == 900


def test_concurrent_outcomes_credit_only_successful_sign_ins(auth: AuthContext) -> None:
    auth.claim()
    passwords = [PASSWORD, WRONG] * 4
    barrier = Barrier(len(passwords))

    def sign_in(password: str) -> bool:
        barrier.wait(timeout=10)
        try:
            auth.service.login(USERNAME, password, ADDRESS)
        except AuthError as error:
            assert error.code == "invalid_credentials"
            return False
        return True

    with ThreadPoolExecutor(max_workers=len(passwords)) as pool:
        outcomes = list(pool.map(sign_in, passwords))
    assert outcomes == [True, False] * 4
    assert counts(auth) == {ACCOUNT_KEY: 4, ADDRESS_KEY: 4, PAIR_KEY: 4}


def test_cleanup_releases_expired_addresses_before_login(auth: AuthContext) -> None:
    first_cleanup = Event()
    both_cleaning = Barrier(2)

    def pause(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        if statement.startswith("DELETE FROM auth_rate"):
            first_cleanup.set()
            both_cleaning.wait(timeout=10)

    def expire(address: str) -> None:
        with auth.database.session() as session:
            session.add(
                RateRow(
                    key="address:" + address,
                    window_start=auth.clock() - timedelta(hours=1),
                    count=1,
                )
            )

    # Each admission deletes the expired address that the other admission needs.
    first, second = digest("first-host"), digest("second-host")
    expire(second)
    event.listen(auth.repository.database.engine, "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(auth.repository.admit_login, digest(USERNAME), first, auth.clock())
            assert first_cleanup.wait(timeout=10)
            expire(first)
            two = pool.submit(auth.repository.admit_login, digest(USERNAME), second, auth.clock())
            assert one.result() and two.result()
    finally:
        event.remove(auth.repository.database.engine, "after_cursor_execute", pause)
    assert counts(auth)[ACCOUNT_KEY] == 2


def test_concurrent_reservations_never_exceed_the_limit(auth: AuthContext) -> None:
    def reserve(_index: int) -> bool:
        attempt = auth.repository.admit_login(digest(USERNAME), digest(ADDRESS), auth.clock())
        return attempt is not None

    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted = list(pool.map(reserve, range(24)))
    assert sum(admitted) == 10
    # An attempt that the limit refused is not a failed sign-in from the address.
    assert counts(auth) == {ACCOUNT_KEY: 10, ADDRESS_KEY: 10, PAIR_KEY: 10}


def test_late_success_cannot_credit_a_newer_window(auth: AuthContext) -> None:
    auth.claim()
    owner = auth.repository.owner()
    attempt = auth.repository.admit_login(digest(USERNAME), digest(ADDRESS), auth.clock())
    assert owner is not None and attempt is not None
    auth.clock.instant += timedelta(minutes=15)
    fail(auth)
    auth.repository.create_session(
        digest("synthetic-late-cookie"), auth.clock(), owner.password_hash, None, attempt
    )
    assert counts(auth) == {ACCOUNT_KEY: 1, ADDRESS_KEY: 1, PAIR_KEY: 1}


def test_rejected_session_creation_keeps_its_attempt_counted(auth: AuthContext) -> None:
    auth.claim()
    attempt = auth.repository.admit_login(digest(USERNAME), digest(ADDRESS), auth.clock())
    assert attempt is not None
    with pytest.raises(AuthError, match="invalid_credentials"):
        auth.repository.create_session(
            digest("synthetic-fenced-cookie"), auth.clock(), "replaced-hash", None, attempt
        )
    assert counts(auth) == {ACCOUNT_KEY: 1, ADDRESS_KEY: 1, PAIR_KEY: 1}


def test_recovery_ends_a_lockout_without_resetting_request_budgets(auth: AuthContext) -> None:
    auth.claim()
    for _index in range(10):
        fail(auth)
    for index in range(20):
        assert auth.repository.admit_login(
            digest(f"synthetic-account-{index}"), digest(ADDRESS), auth.clock()
        )
    assert counts(auth)[ACCOUNT_KEY] == 10 and counts(auth)[ADDRESS_KEY] == 30
    with pytest.raises(AuthError, match="rate_limited"):
        auth.service.login(USERNAME, PASSWORD, ADDRESS)
    assert auth.repository.admit_request("session:synthetic", auth.clock())
    replacement = "replacement-synthetic-password-for-auth-tests"
    auth.service.recover(replacement)
    assert counts(auth) == {"request:session:synthetic": 1}
    principal, cookie = auth.service.login(USERNAME, replacement, ADDRESS)
    assert auth.service.authenticate(None, cookie) == principal
