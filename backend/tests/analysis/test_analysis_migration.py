"""Revision 20 keeps what was stored before it, and gives each process only its rights."""

import json
from datetime import datetime

import pytest
from bunnyui.storage.accounts import Account
from bunnyui.storage.analysis_tables import (
    AnalysisRunRow,
    AnalysisSpendRow,
    AnalysisThreadRow,
    AnalysisTurnRow,
)
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from bunnyui.storage.weather_tables import WeatherSiteRow
from sqlalchemy import delete, text
from sqlalchemy.exc import ProgrammingError

from backend.tests.analysis.test_mesh_facts import at, collected, install, links
from backend.tests.analysis.test_outbound_payloads import candidate as position
from backend.tests.data.test_migrations import empty_schema, schema_tables
from backend.tests.evidence.support import downgrade
from backend.tests.process_accounts import Accounts
from backend.tests.retention.support import SOURCE, packet, reception

pytestmark = pytest.mark.integration
BEFORE = "20261225_19"


def thread(state: str) -> list[object]:
    run = AnalysisRunRow(
        id="run",
        thread_id="thread",
        position=1,
        follows=0,
        state=state,
        actor_id="session:fictional",
        question="Fictional?",
        asked="Fictional?",
        removed=0,
        scope={},
        model="fictional",
        reserved=0,
        created_at=at(1),
        evidence={},
        problems=[],
        tool_calls=0,
        repairs=0,
        attempts=0,
    )
    turn = AnalysisTurnRow(run_id="run", number=1, state="ready", payload="{}", worst_case=1)
    head = AnalysisThreadRow(
        id="thread",
        owner="owner",
        created_at=at(1),
        updated_at=at(1),
        expires_at=at(2),
        aliases=[],
    )
    return [head, run, turn]


def add(database: Database, rows: list[object]) -> None:
    with database.session() as session:
        for row in rows:
            session.add(row)
            session.flush()


def contents(database: Database, tables: set[str]) -> dict[str, list[str]]:
    """Return every stored row, except the revision and the rights that a migration replaces."""
    with database.session() as session:
        return {
            table: sorted(session.scalars(text(f'SELECT to_jsonb(t)::text FROM "{table}" t')))
            for table in sorted(tables - {"alembic_version"})
        }


def test_a_populated_database_upgrades_and_downgrades(database: Database) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate, BEFORE)
        earlier = schema_tables(candidate, schema)
        install(
            candidate,
            packet("one"),
            reception("one-a", "one", at(1)),
            reception("one-b", "one", at(2)),
            *links(3, 1, 4.0),
            collected(SOURCE, 0, 24, "connected"),
            position(1, 42.5, -83.5),
        )
        before = contents(candidate, earlier)
        filled = {table for table, rows in before.items() if rows}
        assert filled >= {
            "network_config",
            "source_projection",
            "node_projection",
            "packet_fact",
            "reception_fact",
            "link_fact",
            "position_candidate",
        }
        migrate(candidate)
        assert candidate.schema_ready()
        added = schema_tables(candidate, schema) - earlier
        assert {"analysis_run", "analysis_thread", "source_settings_history"} <= added
        # Later migrations add default alerts and `runtime_state.messages_sequence`; downgrade
        # below removes both.
        kept = before.keys() - {"rule", "rule_runtime", "runtime_state"}
        assert contents(candidate, kept) == {table: before[table] for table in kept}
        upgraded_state = [
            json.loads(row) for row in contents(candidate, {"runtime_state"})["runtime_state"]
        ]
        assert upgraded_state == [
            {**json.loads(row), "messages_sequence": 0} for row in before["runtime_state"]
        ]
        # A preview was never sent, so it does not prevent anything.
        add(candidate, thread("draft"))
        downgrade(candidate, BEFORE)
        assert candidate.schema_ready(BEFORE)
        assert schema_tables(candidate, schema) == earlier
        assert contents(candidate, earlier) == before
        migrate(candidate)
        assert candidate.schema_ready()


def spending() -> list[object]:
    return [AnalysisSpendRow(run_id="deleted", started_at=at(1), model="fictional", reserved=1)]


def site() -> list[object]:
    created: datetime = at(1)
    return [
        WeatherSiteRow(
            id="site",
            name="Fictional",
            latitude=42.5,
            longitude=-83.5,
            revision=1,
            created_at=created,
        )
    ]


@pytest.mark.parametrize(
    ("rows", "reason", "kind"),
    [
        (thread("completed"), "analysis threads prevent this downgrade", AnalysisThreadRow),
        # The thread was deleted, and the budgets still know what it cost.
        (spending(), "spending records prevent this downgrade", AnalysisSpendRow),
        (site(), "weather sites prevent this downgrade", WeatherSiteRow),
    ],
    ids=["thread", "spending", "weather site"],
)
def test_a_downgrade_that_would_lose_something_changes_nothing(
    database: Database, rows: list[object], reason: str, kind: type
) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate)
        add(candidate, rows)
        tables = schema_tables(candidate, schema)
        before = contents(candidate, tables)
        with pytest.raises(RuntimeError, match=reason):
            downgrade(candidate, BEFORE)
        assert candidate.schema_ready()
        assert schema_tables(candidate, schema) == tables
        assert contents(candidate, tables) == before
        with candidate.session() as session:
            session.execute(delete(kind))
        downgrade(candidate, BEFORE)
        assert candidate.schema_ready(BEFORE)


HIDDEN = ("question", "asked", "scope", "evidence", "answer", "problems")
DENIED = [
    *(
        (account, f"SELECT {column} FROM analysis_run")
        for account in (Account.WORKER, Account.CONNECTORS)
        for column in HIDDEN
    ),
    (Account.WORKER, "SELECT aliases FROM analysis_thread"),
    (Account.WORKER, "UPDATE analysis_thread SET expires_at = expires_at"),
    (Account.WORKER, "UPDATE analysis_run SET state = state"),
    (Account.WORKER, "SELECT number FROM analysis_turn"),
    (Account.WORKER, "DELETE FROM analysis_turn"),
    (Account.WORKER, "UPDATE analysis_spend SET cost = 0"),
    (Account.WORKER, "SELECT id FROM analysis_settings"),
    (Account.CONNECTORS, "SELECT id FROM analysis_thread"),
    *(
        (Account.CONNECTORS, f"UPDATE analysis_turn SET {column} = {column}")
        for column in ("payload", "worst_case", "run_id", "number")
    ),
    (Account.CONNECTORS, "DELETE FROM analysis_turn"),
    (Account.CONNECTORS, "UPDATE analysis_run SET access_until = access_until"),
    (Account.CONNECTORS, "UPDATE analysis_run SET deadline_at = deadline_at"),
    (Account.CONNECTORS, "UPDATE analysis_run SET reserved = reserved"),
    (Account.CONNECTORS, "UPDATE analysis_spend SET reserved = reserved"),
    (Account.CONNECTORS, "DELETE FROM analysis_spend"),
    (Account.CONNECTORS, "UPDATE analysis_settings SET enabled = enabled"),
    (Account.CONNECTORS, "SELECT id FROM auth_session"),
    (Account.CONNECTORS, "SELECT id FROM auth_credential"),
    (Account.APP, "SELECT secret_ciphertext FROM analysis_settings"),
]
ALLOWED = [
    (Account.WORKER, "SELECT id, thread_id, state, created_at FROM analysis_run"),
    # The requests of a run go with its thread, although the worker cannot name them.
    (Account.WORKER, "DELETE FROM analysis_thread"),
    (Account.WORKER, "DELETE FROM analysis_spend"),
    (Account.CONNECTORS, "SELECT payload, worst_case FROM analysis_turn"),
    (Account.CONNECTORS, "UPDATE analysis_turn SET state = state, reply = reply, cost = cost"),
    (Account.CONNECTORS, "SELECT access_until, deadline_at FROM analysis_run"),
    (Account.CONNECTORS, "UPDATE analysis_run SET state = state, code = code"),
    (Account.CONNECTORS, "UPDATE analysis_spend SET cost = cost, settled_at = settled_at"),
    (Account.CONNECTORS, "SELECT secret_ciphertext FROM analysis_settings"),
]


def test_each_account_reads_and_changes_only_its_part_of_a_question(
    database: Database, process_accounts: Accounts
) -> None:
    add(database, [*thread("completed"), *spending()])

    def run(account: Account, statement: str) -> None:
        with process_accounts.database(database.engine, account).session() as session:
            session.execute(text(statement))

    for account, statement in DENIED:
        with pytest.raises(ProgrammingError, match="permission denied") as caught:
            run(account, statement)
        assert caught.value.statement == statement
    for account, statement in ALLOWED:
        run(account, statement)
    with database.session() as session:
        assert session.scalar(text("SELECT count(*) FROM analysis_turn")) == 0
