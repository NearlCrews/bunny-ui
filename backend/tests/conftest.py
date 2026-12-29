"""Supply the isolated PostgreSQL fixture and enforce required integration coverage.

Integration tests skip when their owned fixture is absent. The complete foundation gate
supplies every fixture and sets BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES=1, which turns a
skipped integration test into a failure. Tests without the integration marker keep their
own skip conditions in both modes.
"""

import json
import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from bunnyui.storage.accounts import Account
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from process_accounts import PASSWORDS, Accounts, install
from sqlalchemy import text
from sqlalchemy.engine import URL, Engine


def integration_required() -> bool:
    return os.environ.get("BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES") == "1"


def required_skip(longrepr: object) -> str:
    # Pytest reports skips as a path, line, and reason tuple.
    reason = cast(tuple[object, ...], longrepr)[-1] if isinstance(longrepr, tuple) else longrepr
    return f"Required integration coverage did not run. {reason}"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test that uses the database, so that no run can miss one without the marker."""
    for item in items:
        if "database" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.integration)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if (
        integration_required()
        and report.skipped
        and not hasattr(report, "wasxfail")
        and item.get_closest_marker("integration") is not None
    ):
        report.longrepr = required_skip(report.longrepr)
        report.outcome = "failed"
    return report


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    report = yield
    # A module-level skip produces no items, so its source is the only marker evidence.
    if (
        integration_required()
        and report.skipped
        and isinstance(collector, pytest.Module)
        and "pytest.mark.integration" in collector.path.read_text(encoding="utf-8")
    ):
        report.longrepr = required_skip(report.longrepr)
        report.outcome = "failed"
    return report


@contextmanager
def isolated_database(config_path: str) -> Generator[Database]:
    """Give one caller a migrated schema of its own in the owned fixture, and remove it."""
    configuration = json.loads(Path(config_path).read_text())
    if configuration["host"] != "127.0.0.1" or not configuration.get("fixture_only"):
        pytest.fail("database integration tests require an explicitly isolated loopback fixture")
    password = Path(configuration["password_file"]).read_text().strip()
    url = URL.create(
        "postgresql+psycopg",
        username=configuration["user"],
        password=password,
        host=configuration["host"],
        port=configuration["port"],
        database=configuration["name"],
    )
    schema = "ht_test_" + uuid4().hex
    control = Database(url)
    with control.engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = Database(url, schema=schema)
    try:
        migrate(isolated, passwords=PASSWORDS)
        yield isolated
    finally:
        isolated.dispose()
        with control.engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()


@pytest.fixture
def database() -> Iterator[Database]:
    config_path = os.environ.get("BUNNY_UI_TEST_DATABASE_CONFIG")
    if not config_path:
        pytest.skip(
            "isolated PostgreSQL fixture configuration was not provided; "
            "run npm run verify:foundation"
        )
    with isolated_database(config_path) as isolated:
        yield isolated


@pytest.fixture(autouse=True)
def process_accounts(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Accounts | None]:
    """Run each process's code under its own database account in every integration test."""
    if request.node.get_closest_marker("integration") is None:
        yield None
        return
    accounts = Accounts()
    install(monkeypatch, accounts)
    try:
        yield accounts
    finally:
        accounts.dispose()


@pytest.fixture
def app_engine(database: Database, process_accounts: Accounts) -> Engine:
    """Return the connections of the app, for a test that observes or interrupts its statements."""
    return process_accounts.database(database.engine, Account.APP).engine


@pytest.fixture
def worker_engine(database: Database, process_accounts: Accounts) -> Engine:
    return process_accounts.database(database.engine, Account.WORKER).engine
