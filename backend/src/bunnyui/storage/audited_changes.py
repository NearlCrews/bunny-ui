"""One administrator's change: applied once for each request key, and recorded."""

from collections.abc import Callable
from datetime import datetime
from uuid import uuid7

from bunnyui.domain.pages import selection_fingerprint
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.sources import release_request
from sqlalchemy import text
from sqlalchemy.orm import Session


def change_once(
    database: Database,
    clock: Callable[[], datetime],
    lock: int,
    action: str,
    actor: str,
    request_key: str,
    request: object,
    apply: Callable[[Session, datetime], tuple[str, str]],
) -> str:
    """Apply a change once, and return the ID that it concerns. A retry applies nothing.

    `lock` serializes the checks that look at more than one row. `apply` returns the ID and
    the recorded result.
    """
    key = f"{action}:{selection_fingerprint([actor, request_key])}"
    fingerprint = selection_fingerprint(request)
    with database.session() as session:
        prior = lookup_request(session, key, fingerprint, expire=release_request, clock=clock)
        if prior is not None:
            return str(prior["id"])
        session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
        now = clock()
        id, result = apply(session, now)
        record_audit(session, now, actor, action, id, result)
        remember_request(session, key, fingerprint, {"id": id}, now)
        return id


def record_audit(
    session: Session, at: datetime, actor: str, action: str, target: str, result: str
) -> None:
    session.add(
        AuditRow(
            id=str(uuid7()),
            occurred_at=at,
            actor_id=actor,
            action=action,
            target_id=target,
            result=result,
        )
    )
