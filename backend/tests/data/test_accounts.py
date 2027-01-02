"""Each process account has exactly the rights in the list, in a new and in an older database."""

from datetime import date

import pytest
from bunnyui.storage import accounts
from bunnyui.storage.accounts import PARTITIONED, RIGHTS, Account, Right, apply_accounts
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import TRACEROUTE_RECEIPTS
from bunnyui.storage.ingestion import ensure_ingestion_partitions
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import Base
from bunnyui.storage.owner_operations import GRANTS
from process_accounts import PASSWORDS, Accounts
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError, ProgrammingError

from backend.tests.evidence.support import downgrade

pytestmark = pytest.mark.integration
OPERATIONS = {"S": "SELECT", "I": "INSERT", "U": "UPDATE", "D": "DELETE"}
SEALED = {
    ("source_configuration", "secret_ciphertext"),
    ("channel_config", "secret_ciphertext"),
    ("tailscale_access", "secret_ciphertext"),
}
PRIVATE = {name for name in Base.metadata.tables if name.startswith("auth_")} - {"auth_audit"}


def table_right(connection: Connection, account: Account, table: str, operation: str) -> bool:
    return bool(
        connection.scalar(
            text("SELECT has_table_privilege(:account, :table, :operation)"),
            {"account": account.value, "table": table, "operation": operation},
        )
    )


def column_rights(connection: Connection, account: Account, table: str, operation: str) -> set[str]:
    return set(
        connection.scalars(
            text(
                "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:table) "
                "AND attnum > 0 AND NOT attisdropped "
                "AND has_column_privilege(CAST(:account AS name), attrelid, attnum, :operation)"
            ),
            {"account": account.value, "table": table, "operation": operation},
        )
    )


def refused(database: Database, statement: str) -> bool:
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql(statement)
    except ProgrammingError as error:
        assert getattr(error.orig, "sqlstate", None) == "42501"
        return True
    return False


def test_every_table_has_a_decision() -> None:
    assert set(RIGHTS) == {
        *Base.metadata.tables,
        TRACEROUTE_RECEIPTS.name,
        GRANTS.name,
        "alembic_version",
    }


def test_each_account_has_exactly_the_listed_rights(database: Database) -> None:
    with database.engine.connect() as connection:
        for table, rights in RIGHTS.items():
            for account in Account:
                if table == PARTITIONED and account is Account.WORKER:
                    continue
                right = rights.get(account)
                columns = set(connection.exec_driver_sql(f"SELECT * FROM {table} LIMIT 0").keys())
                allowed = right.operations if right is not None else ""
                hidden = set(right.hidden if right is not None else ())
                for letter, operation in OPERATIONS.items():
                    whole = letter in allowed and not (letter == "S" and hidden)
                    assert table_right(connection, account, table, operation) is whole, (
                        account,
                        table,
                        operation,
                    )
                expected = columns - hidden if "S" in allowed else set[str]()
                assert column_rights(connection, account, table, "SELECT") == expected
                if right is not None and right.updates:
                    updates = column_rights(connection, account, table, "UPDATE")
                    assert updates == set(right.updates)
                for operation in ("TRUNCATE", "REFERENCES", "TRIGGER"):
                    assert not table_right(connection, account, table, operation)


def test_the_app_can_read_traceroute_receipt_ids_but_not_the_packet_payload(
    database: Database, process_accounts: Accounts
) -> None:
    app = process_accounts.database(database.engine, Account.APP)
    with app.engine.connect() as connection:
        receipts = connection.exec_driver_sql("SELECT * FROM traceroute_receipt LIMIT 0")
        assert set(receipts.keys()) == {"packet", "forward_receipt", "reverse_receipt"}
    assert refused(app, "SELECT payload FROM logical_packet")


def test_only_the_connectors_read_sealed_secrets_and_no_session(
    database: Database, process_accounts: Accounts
) -> None:
    for table, column in SEALED:
        statement = f"SELECT {column} FROM {table}"
        assert refused(process_accounts.database(database.engine, Account.APP), statement)
        assert refused(process_accounts.database(database.engine, Account.WORKER), statement)
        assert not refused(
            process_accounts.database(database.engine, Account.CONNECTORS), statement
        )
    for table in PRIVATE:
        for account in (Account.WORKER, Account.CONNECTORS):
            assert refused(
                process_accounts.database(database.engine, account), f"SELECT * FROM {table}"
            )


def test_no_account_changes_the_schema_or_another_role(
    database: Database, process_accounts: Accounts
) -> None:
    for account in Account:
        connected = process_accounts.database(database.engine, account)
        for statement in (
            "ALTER TABLE runtime_state ADD COLUMN extra integer",
            "DROP TABLE rule_run",
            "TRUNCATE auth_audit",
            "CREATE TEMPORARY TABLE scratch (id integer)",
            f"ALTER ROLE {account} SUPERUSER",
            "SET ROLE bunnyui",
            "COPY runtime_state TO PROGRAM 'true'",
        ):
            assert refused(connected, statement), (account, statement)
        # The worker creates the daily partitions, and PostgreSQL has no narrower right for that.
        worker = account is Account.WORKER
        assert refused(connected, "CREATE TABLE scratch (id integer)") is not worker
        change = f"ALTER TABLE {PARTITIONED} ADD COLUMN extra integer"
        assert refused(connected, change) is not worker


def test_the_worker_owns_the_history_and_nothing_else(database: Database) -> None:
    with database.engine.connect() as connection:
        owned = set(
            connection.scalars(
                text(
                    "SELECT relname FROM pg_class WHERE relkind IN ('r', 'p') "
                    "AND relnamespace = current_schema()::regnamespace "
                    "AND pg_get_userbyid(relowner) = :worker"
                ),
                {"worker": Account.WORKER.value},
            )
        )
        attributes = connection.execute(
            text(
                "SELECT bool_or(rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit "
                "OR rolreplication OR rolbypassrls), count(*) FROM pg_roles "
                "WHERE rolname LIKE 'bunnyui\\_%'"
            )
        ).one()
        public = connection.scalar(
            text(
                "SELECT count(*) FROM pg_class, aclexplode(relacl) AS acl "
                "WHERE relnamespace = current_schema()::regnamespace AND acl.grantee = 0"
            )
        )
    assert PARTITIONED in owned
    assert all(name.startswith(PARTITIONED) for name in owned)
    assert tuple(attributes) == (False, len(Account))
    assert public == 0


def test_applying_the_list_again_removes_a_right_that_left_it(database: Database) -> None:
    with database.engine.begin() as connection:
        connection.exec_driver_sql(
            f"GRANT SELECT ON auth_session TO {Account.WORKER};"
            f"GRANT SELECT (secret_ciphertext) ON channel_config TO {Account.APP};"
            "GRANT SELECT ON message_text TO PUBLIC"
        )
    migrate(database)
    with database.engine.connect() as connection:
        assert not table_right(connection, Account.WORKER, "auth_session", "SELECT")
        assert "secret_ciphertext" not in column_rights(
            connection, Account.APP, "channel_config", "SELECT"
        )
    test_each_account_has_exactly_the_listed_rights(database)


def test_an_older_database_with_one_account_gains_the_others(database: Database) -> None:
    accounts_text = ", ".join(account.value for account in Account)
    day = date(2026, 12, 20)
    partition = f"{PARTITIONED}_{day:%Y%m%d}"
    with database.session() as session:
        ensure_ingestion_partitions(session, [day])
    downgrade(database, "20261225_18")
    # Before revision 19, one account owned everything, and the others had no right at all.
    with database.engine.begin() as connection:
        connection.exec_driver_sql(f"REASSIGN OWNED BY {accounts_text} TO CURRENT_USER")
        connection.exec_driver_sql(f"DROP OWNED BY {accounts_text}")
        connection.exec_driver_sql("UPDATE storage_policy SET revision = 41")
        assert not table_right(connection, Account.WORKER, PARTITIONED, "SELECT")
        assert not table_right(connection, Account.APP, "auth_session", "SELECT")
    migrate(database, passwords=PASSWORDS)
    test_each_account_has_exactly_the_listed_rights(database)
    test_the_worker_owns_the_history_and_nothing_else(database)
    with database.engine.connect() as connection:
        assert connection.scalar(text("SELECT revision FROM storage_policy")) == 41
        assert connection.scalar(text("SELECT to_regclass(:name)"), {"name": partition})


def test_a_new_password_replaces_the_old_one_and_never_reaches_a_statement(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account.CONNECTORS
    statements: list[str] = []
    execute = Connection.exec_driver_sql

    def record(self: Connection, statement: str, *values: object, **named: object) -> object:
        statements.append(statement)
        return execute(self, statement, *values, **named)  # type: ignore[arg-type]

    monkeypatch.setattr(Connection, "exec_driver_sql", record)
    replacement = "fixture-only-replacement"
    old = Database(database.engine.url.set(username=account.value, password=PASSWORDS[account]))
    new = Database(database.engine.url.set(username=account.value, password=replacement))
    try:
        with database.engine.begin() as connection:
            apply_accounts(connection, {account: replacement})
        assert new.engine.connect().closed is False
        with pytest.raises(OperationalError):
            old.engine.connect()
        assert any("SCRAM-SHA-256$" in statement for statement in statements)
        assert not any(replacement in statement for statement in statements)
    finally:
        with database.engine.begin() as connection:
            apply_accounts(connection, PASSWORDS)
        old.dispose()
        new.dispose()


def test_no_account_can_call_a_function(database: Database) -> None:
    # A restored database gives this right to everyone, as PostgreSQL does for a new function.
    with database.engine.begin() as connection:
        connection.exec_driver_sql("GRANT EXECUTE ON FUNCTION remove_summary_copies() TO PUBLIC")
        apply_accounts(connection)
        allowed = connection.scalars(
            text(
                "SELECT name FROM unnest(CAST(:names AS text[])) AS name "
                "WHERE has_function_privilege(name, 'remove_summary_copies()', 'EXECUTE')"
            ),
            {"names": [account.value for account in Account]},
        ).all()
    assert allowed == []


def test_a_wrong_list_stops_the_migration(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError):
        Right("X")
    with pytest.raises(ValueError):
        Right.read("SU +id")
    wrong = {**RIGHTS, "rule": {Account.APP: Right("S", hidden=("missing",))}}
    monkeypatch.setattr(accounts, "RIGHTS", wrong)
    with pytest.raises(ValueError, match="unknown column"), database.engine.begin() as connection:
        apply_accounts(connection)
