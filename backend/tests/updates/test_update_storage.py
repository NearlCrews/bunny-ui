"""The decisions about updates in the database, and the migration that adds them."""

import pytest
from bunnyui.domain.updates import UpdateError, UpdateSettings
from bunnyui.storage.accounts import Account
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from bunnyui.storage.updates import PostgresUpdateRepository
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.tests.data.test_migrations import empty_schema, schema_tables
from backend.tests.evidence.support import downgrade

pytestmark = pytest.mark.integration
BEFORE = "20270101_34"


def audited(database: Database) -> list[tuple[str, str, str, str]]:
    with database.session() as session:
        return [
            (row.actor_id, row.action, row.target_id, row.result)
            for row in session.scalars(select(AuditRow).order_by(AuditRow.id))
        ]


def test_a_decision_is_stored_once_and_recorded(database: Database) -> None:
    repository = PostgresUpdateRepository(database)
    assert repository.settings() == UpdateSettings(0, True, None)
    for _ in range(2):
        # The second one is the same request again.
        repository.save(0, True, "0.1.8", "session:one", "key-one")
    assert repository.settings() == UpdateSettings(1, True, "0.1.8")
    repository.save(1, False, "0.1.8", "session:one", "key-two")
    repository.save(2, True, "0.1.8", "session:one", "key-three")
    repository.save(3, True, None, "session:one", "key-four")
    assert repository.settings() == UpdateSettings(4, True, None)
    assert audited(database) == [
        ("session:one", "update.settings", "version", "skipped 0.1.8"),
        ("session:one", "update.settings", "check", "off"),
        ("session:one", "update.settings", "check", "on"),
        ("session:one", "update.settings", "version", "shown"),
    ]


def test_an_old_page_cannot_overwrite_a_newer_decision(database: Database) -> None:
    repository = PostgresUpdateRepository(database)
    repository.save(0, False, None, "session:one", "key-one")
    with pytest.raises(UpdateError) as error:
        repository.save(0, True, None, "session:two", "key-two")
    assert (error.value.code, error.value.status) == ("revision_conflict", 409)
    assert repository.settings() == UpdateSettings(1, False, None)
    assert len(audited(database)) == 1


def test_the_migration_adds_one_row_and_goes_back(database: Database) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate, BEFORE)
        earlier = schema_tables(candidate, schema)
        migrate(candidate)
        assert candidate.schema_ready()
        assert schema_tables(candidate, schema) - earlier == {"update_settings"}
        assert PostgresUpdateRepository(candidate).settings() == UpdateSettings()
        with pytest.raises(IntegrityError), candidate.session() as session:
            session.execute(
                text(
                    "INSERT INTO update_settings (id, revision, check_enabled) VALUES (2, 0, true)"
                )
            )
        downgrade(candidate, BEFORE)
        assert schema_tables(candidate, schema) == earlier
        migrate(candidate)
        assert PostgresUpdateRepository(candidate).settings() == UpdateSettings()


def test_only_the_app_reads_and_changes_it(database: Database) -> None:
    with database.session() as session:
        rights = {
            (account, operation)
            for account in Account
            for operation in ("SELECT", "INSERT", "UPDATE", "DELETE")
            if session.scalar(
                text("SELECT has_table_privilege(:account, 'update_settings', :operation)"),
                {"account": account.value, "operation": operation},
            )
        }
    assert rights == {(Account.APP, "SELECT"), (Account.APP, "UPDATE")}
