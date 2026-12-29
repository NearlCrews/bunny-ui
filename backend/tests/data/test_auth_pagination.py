"""Real PostgreSQL keyset traversal retains tied timestamps across page boundaries."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from bunnyui.domain.auth import digest
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import AuditRow, CredentialRow, SessionRow
from bunnyui.storage.database import Database

pytestmark = pytest.mark.integration
BASE = datetime(2026, 12, 23, tzinfo=UTC)


def seed_auth_pages(database: Database, count: int = 225) -> list[tuple[datetime, str]]:
    keys = [
        (BASE + timedelta(seconds=index // 3), str(UUID(int=index + 1))) for index in range(count)
    ]
    with database.session() as session:
        for at, identity in keys:
            session.add(
                SessionRow(
                    id=identity,
                    token_hash=digest(f"fixture-session:{identity}"),
                    created_at=at,
                    last_seen_at=at,
                    expires_at=at + timedelta(days=30),
                )
            )
            session.add(
                CredentialRow(
                    id=identity,
                    token_hash=digest(f"fixture-credential:{identity}"),
                    name="fixture",
                    scopes=["observe:read"],
                    created_at=at,
                )
            )
            session.add(
                AuditRow(
                    id=identity,
                    occurred_at=at,
                    actor_id="fixture",
                    action="fixture.pagination",
                    target_id="fixture",
                    result="completed",
                )
            )
    return sorted(keys, reverse=True)


def test_session_and_credential_pages_do_not_skip_ties_or_truncate_at_200(
    database: Database,
) -> None:
    expected = seed_auth_pages(database)
    repository = PostgresAuthRepository(database)
    assert len(repository.sessions()) == len(repository.credentials()) == 50
    for fetch in (repository.sessions, repository.credentials):
        seen: list[tuple[datetime, str]] = []
        before = None
        while True:
            rows = fetch(limit=17, before=before)
            if not rows:
                break
            seen.extend((row.created_at, row.id) for row in rows)
            before = (rows[-1].created_at, rows[-1].id)
        assert seen == expected
        assert len({identity for _, identity in seen}) == 225
        assert len(fetch(limit=201)) == 201
        for invalid in (0, 202):
            with pytest.raises(ValueError, match="limit"):
                fetch(limit=invalid)


def test_audit_pages_have_stable_ties_and_half_open_time_filters(database: Database) -> None:
    all_keys = seed_auth_pages(database)
    repository = PostgresAuthRepository(database)
    since, until = BASE + timedelta(seconds=5), BASE + timedelta(seconds=15)
    expected = [key for key in all_keys if since <= key[0] < until]
    seen: list[tuple[datetime, str]] = []
    before = None
    while True:
        rows = repository.audit_entries(limit=4, before=before, since=since, until=until)
        if not rows:
            break
        seen.extend((row.occurred_at, row.id) for row in rows)
        before = (rows[-1].occurred_at, rows[-1].id)
    assert seen == expected
    assert len(seen) == 30
    assert seen[0][0] == until - timedelta(seconds=1)
    assert seen[-1][0] == since
    assert len(repository.audit_entries()) == 100
    assert len(repository.audit_entries(limit=201)) == 201
    with pytest.raises(ValueError, match="limit"):
        repository.audit_entries(limit=202)
