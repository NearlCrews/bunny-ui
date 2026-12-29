"""Shared transaction-scoped request lookup, with operation-specific expiry cleanup."""

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from bunnyui.domain.sources import SourceError
from bunnyui.storage.source_tables import RequestRow
from sqlalchemy import text
from sqlalchemy.orm import Session

REQUEST_RETENTION = timedelta(hours=24)


def lookup_request(
    session: Session,
    key: str,
    fingerprint: str,
    *,
    expire: Callable[[Session, RequestRow], bool],
    clock: Callable[[], datetime],
) -> dict[str, Any] | None:
    """Serialize one key; expiry releases its operation's work slots before reuse."""
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    row = session.get(RequestRow, key)
    if row is None:
        return None
    if row.created_at <= clock() - REQUEST_RETENTION and expire(session, row):
        return None
    if row.fingerprint != fingerprint:
        raise SourceError("idempotency_conflict", 409)
    return row.result


def remember_request(
    session: Session, key: str, fingerprint: str, result: dict[str, Any], now: datetime
) -> None:
    session.add(RequestRow(id=key, fingerprint=fingerprint, result=result, created_at=now))
