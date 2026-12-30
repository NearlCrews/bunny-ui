"""Shared SQL primitives for complete, bounded, and cursor-consistent workspace reads."""

from collections.abc import Collection, Generator
from contextlib import contextmanager
from typing import Any

from bunnyui.domain.observations import Cursor
from bunnyui.domain.workspace import WorkspaceQueryTooLarge
from bunnyui.storage.database import Database, sqlstate
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState
from bunnyui.storage.models import RuntimeState
from sqlalchemy import (
    ARRAY,
    BinaryExpression,
    ColumnElement,
    Result,
    Select,
    String,
    any_,
    collate,
    literal,
)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import InstrumentedAttribute, Session

QUERY_CANCELED = "57014"
STREAM_PAGE = 2_000

type SqlValue = ColumnElement[Any] | InstrumentedAttribute[Any]


def current_evidence(session: Session) -> tuple[RuntimeState, Cursor]:
    state = session.get(RuntimeState, 1)
    if state is None:
        raise RuntimeError("runtime state is missing")
    evidence = session.get(EvidenceState, 1)
    if evidence is None or evidence.version != EVIDENCE_VERSION or not evidence.ready:
        raise RuntimeError("workspace evidence is still being rebuilt")
    return state, Cursor(state.epoch, state.sequence)


@contextmanager
def workspace_session(database: Database) -> Generator[Session]:
    """Open one snapshot, and report a statement timeout as an oversized query.

    A canceled statement has no totals, so its reader fails instead of returning some.
    """
    try:
        with database.session("REPEATABLE READ") as session:
            yield session
    except DBAPIError as error:
        if sqlstate(error) != QUERY_CANCELED:
            raise
        raise WorkspaceQueryTooLarge("workspace query exceeds its statement time limit") from error


@contextmanager
def stream[*Values](session: Session, statement: Select[*Values]) -> Generator[Result[*Values]]:
    """Read rows in pages from a server cursor, and close it even after a partial read."""
    result = session.execute(statement, execution_options={"yield_per": STREAM_PAGE})
    try:
        yield result
    finally:
        result.close()


def code_point(value: SqlValue) -> BinaryExpression[str]:
    """Order text as Python does, whatever locale the database uses."""
    return collate(value, "C")


def among(value: SqlValue, ids: Collection[str]) -> ColumnElement[bool]:
    """Match a bounded set of IDs through one array parameter."""
    return value == any_(literal(sorted(ids), ARRAY(String)))


def storable(value: str) -> bool:
    """Report whether PostgreSQL text can hold a value. Otherwise nothing stored equals it."""
    try:
        return b"\x00" not in value.encode()
    except UnicodeEncodeError:
        return False
