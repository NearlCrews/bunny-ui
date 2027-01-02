"""Apply explicit schema revisions under a PostgreSQL transaction advisory lock."""

from collections.abc import Mapping
from pathlib import Path

from alembic import command
from alembic.config import Config
from bunnyui.storage.accounts import Account, apply_accounts
from bunnyui.storage.database import SCHEMA_REVISION, Database
from bunnyui.storage.evidence_rebuild import resume_evidence
from sqlalchemy import text

MIGRATION_LOCK = 478033288741
LATEST = "head"
# The installer stops everything else first, so a longer wait only hides what is in the way.
LOCK_TIMEOUT = "30s"


def migrate(
    database: Database, target: str = LATEST, *, passwords: Mapping[Account, str] | None = None
) -> None:
    """Upgrade to a revision, and then finish any evidence rebuild that is incomplete.

    Only the latest schema is certain to have evidence tables in their current form, so an
    explicit earlier target never starts or continues a rebuild. For the same reason, only the
    latest schema gives the process accounts their rights.
    """
    latest = target in {LATEST, SCHEMA_REVISION}
    configuration = Config()
    configuration.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "migrations")
    )
    with database.engine.begin() as connection:
        # Interactive queries use a shorter limit. Migration and its lock use the
        # same time allowance as the fixture's maintenance process.
        connection.execute(text("SET LOCAL statement_timeout = '30min'"))
        connection.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        connection.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": MIGRATION_LOCK})
        configuration.attributes["connection"] = connection
        command.upgrade(configuration, target)
        if latest:
            apply_accounts(connection, passwords)
    if latest:
        resume_evidence(database)
