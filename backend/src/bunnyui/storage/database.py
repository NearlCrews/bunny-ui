"""PostgreSQL connections and transaction boundaries, without application policy."""

import re
from collections.abc import Generator
from contextlib import contextmanager

from bunnyui.storage.evidence_tables import EVIDENCE_VERSION
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session

SCHEMA_REVISION = "20270101_35"
# Lock timeout, deadlock, serialization failure, and statement timeout. A later try can work.
RETRYABLE_STATES = frozenset({"55P03", "40P01", "40001", "57014"})


def sqlstate(error: DBAPIError) -> str | None:
    """Return the server's error code, or None for an error raised inside the driver."""
    code = getattr(error.orig, "sqlstate", None)
    return code if isinstance(code, str) else None


class Database:
    def __init__(self, url: str | URL, *, schema: str | None = None) -> None:
        options = (
            "-c timezone=UTC"
            " -c statement_timeout=10000"
            " -c tcp_keepalives_idle=5"
            " -c tcp_keepalives_interval=2"
            " -c tcp_keepalives_count=2"
            " -c tcp_user_timeout=5000"
        )
        if schema is not None:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
                raise ValueError("invalid database schema")
            options += f" -c search_path={schema}"
        self.engine: Engine = create_engine(
            url,
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "options": options,
                "connect_timeout": 5,
                "tcp_user_timeout": 5000,
                "keepalives_idle": 5,
                "keepalives_interval": 2,
                "keepalives_count": 2,
            },
        )
        if self.engine.dialect.name != "postgresql":
            self.engine.dispose()
            raise ValueError("BunnyUI requires PostgreSQL")

    @contextmanager
    def session(self, isolation_level: str | None = None) -> Generator[Session]:
        with self.engine.connect() as connection:
            if isolation_level is not None:
                connection = connection.execution_options(isolation_level=isolation_level)
            with Session(bind=connection, expire_on_commit=False) as session, session.begin():
                yield session

    def current_schema(self) -> str:
        """Name the schema, which a child process has to be told."""
        with self.engine.connect() as connection:
            return str(connection.exec_driver_sql("SELECT current_schema()").scalar_one())

    def schema_ready(self, expected: str = SCHEMA_REVISION) -> bool:
        try:
            with self.engine.connect() as connection:
                actual = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                if actual != expected:
                    return False
                if expected != SCHEMA_REVISION:
                    return True
                evidence = connection.execute(
                    text("SELECT version, ready FROM evidence_state WHERE id = 1")
                ).one_or_none()
                return (
                    evidence is not None and evidence[0] == EVIDENCE_VERSION and evidence[1] is True
                )
        except SQLAlchemyError:
            return False

    def dispose(self) -> None:
        self.engine.dispose()
