"""Upgrade stored question spending and separate the new process permissions."""

from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.analysis_runs import Spending, SpendingPurpose
from bunnyui.domain.summaries import DEFAULT_SUMMARY_LIMIT
from bunnyui.storage.accounts import Account
from bunnyui.storage.analysis_spending import read_spending, settle_cost
from bunnyui.storage.analysis_tables import AnalysisSpendRow
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from backend.tests.data.test_migrations import empty_schema, schema_tables
from backend.tests.evidence.support import downgrade
from backend.tests.process_accounts import Accounts

pytestmark = pytest.mark.integration
BEFORE = "20261227_24"
NOW = datetime(2026, 12, 29, 8, tzinfo=UTC)


def test_upgrade_backfills_questions_and_keeps_open_and_settled_summary_costs_separate(
    database: Database,
) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate, BEFORE)
        earlier = schema_tables(candidate, schema)
        with candidate.session() as session:
            session.execute(
                text(
                    "INSERT INTO analysis_spend "
                    "(run_id, started_at, model, reserved, cost, settled_at) "
                    "VALUES ('old', :now, 'fictional', 30, 12, :now)"
                ),
                {"now": NOW},
            )
        migrate(candidate)
        assert candidate.schema_ready()
        with candidate.session() as session:
            assert session.scalar(text("SELECT month_limit FROM summary_settings")) == (
                DEFAULT_SUMMARY_LIMIT
            )
            assert read_spending(session, NOW) == Spending(12, 12)
            session.add(
                AnalysisSpendRow(
                    run_id="summary",
                    started_at=NOW - timedelta(days=60),
                    model="fictional",
                    reserved=80,
                    purpose=SpendingPurpose.SUMMARY,
                )
            )
            session.flush()
            assert read_spending(session, NOW) == Spending(12, 12)
            assert read_spending(session, NOW, SpendingPurpose.SUMMARY) == Spending(80, 80)
            settle_cost(session, "summary", 31, NOW)
            settle_cost(session, "summary", 999, NOW)
            assert read_spending(session, NOW, SpendingPurpose.SUMMARY) == Spending(31, 31)
        with pytest.raises(RuntimeError, match="summary settings, schedules, or spending"):
            downgrade(candidate, BEFORE)
        assert candidate.schema_ready()
        with candidate.session() as session:
            session.execute(text("DELETE FROM analysis_spend WHERE run_id = 'summary'"))
        downgrade(candidate, BEFORE)
        assert schema_tables(candidate, schema) == earlier
        with candidate.session() as session:
            assert session.execute(text("SELECT run_id, cost FROM analysis_spend")).one() == (
                "old",
                12,
            )


@pytest.mark.parametrize(
    ("account", "statement"),
    [
        (Account.WORKER, "SELECT payload FROM summary_request"),
        (Account.WORKER, "SELECT result FROM summary_run"),
        (Account.WORKER, "DELETE FROM summary_run WHERE expires_at <= now()"),
        (Account.WORKER, "SELECT definition FROM summary_schedule"),
        (Account.WORKER, "SELECT body FROM message_text"),
        (Account.CONNECTORS, "SELECT body FROM message_text"),
        (Account.CONNECTORS, "SELECT owner FROM summary_schedule"),
        (Account.CONNECTORS, "SELECT result FROM summary_run"),
        (Account.CONNECTORS, "UPDATE summary_request SET payload = payload"),
        (Account.CONNECTORS, "UPDATE summary_request SET worst_case = worst_case"),
        (Account.CONNECTORS, "UPDATE summary_run SET access_until = access_until"),
    ],
)
def test_processes_cannot_read_private_summary_fields_or_rewrite_a_payload(
    database: Database, process_accounts: Accounts, account: Account, statement: str
) -> None:
    restricted = process_accounts.database(database.engine, account)
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        restricted.session() as session,
    ):
        session.execute(text(statement))


def test_processes_can_do_their_defined_summary_work(
    database: Database, process_accounts: Accounts
) -> None:
    with process_accounts.database(database.engine, Account.CONNECTORS).session() as session:
        session.execute(text("SELECT payload, cost FROM summary_request"))
        session.execute(text("UPDATE summary_request SET reply = reply, cost = cost"))
