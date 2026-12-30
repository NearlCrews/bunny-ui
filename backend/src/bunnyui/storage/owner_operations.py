"""Private receipt representation and expiry rules within the shared radio command queue."""

from datetime import datetime, timedelta
from typing import cast

from bunnyui.domain.auth import AuthError
from bunnyui.domain.owner_management import (
    OWNER_OPERATIONS,
    OwnerOperation,
    OwnerSnapshot,
    OwnerState,
)
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.sql_workspace import storable
from sqlalchemy import DateTime, String, column, or_, select, table
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import Session

ACTIVE = ("owner_queued", "owner_reading", "owner_writing", "owner_checking")
WRITE_POSSIBLE = ("owner_writing", "owner_checking")
DEADLINE = timedelta(seconds=60)
SNAPSHOT_LIFE = timedelta(minutes=5)
GRANTS = table("owner_management_actor", column("actor", String))


def permitted(session: Session, actor: str) -> bool:
    return session.scalar(select(GRANTS.c.actor).where(GRANTS.c.actor == actor)) is not None


def expiration(row: CommandRow) -> datetime:
    return datetime.fromisoformat(row.request["expires_at"])


def _lost_state(row: CommandRow, code: str) -> str:
    # A backup may precede dispatch even if the real radio was written after that backup.
    if row.state in WRITE_POSSIBLE or (
        code == "installation_restored" and row.operation == "owner_rename"
    ):
        return "owner_unknown"
    return "owner_rejected"


def loss(row: CommandRow, code: str, now: datetime) -> None:
    row.state = _lost_state(row, code)
    row.reason = code
    row.changed_at = now


def effective(row: CommandRow, state: RuntimeState, now: datetime) -> tuple[str, str | None]:
    if row.state in ACTIVE and (row.epoch != state.epoch or now >= expiration(row)):
        code = "installation_restored" if row.epoch != state.epoch else "owner_operation_expired"
        return _lost_state(row, code), code
    return row.state, row.reason


def snapshot(row: CommandRow | None) -> OwnerSnapshot | None:
    if row is None or not row.evidence:
        return None
    item = row.evidence[0]
    return OwnerSnapshot(
        item["long_name"],
        item["revision"],
        datetime.fromisoformat(item["read_at"]),
        item.get("rename_blocked_reason"),
    )


def operation(row: CommandRow, state: RuntimeState, now: datetime) -> OwnerOperation:
    status, code = effective(row, state, now)
    return OwnerOperation(
        row.id,
        row.target_id,
        row.source_id,
        "rename" if row.operation == "owner_rename" else "read",
        cast(OwnerState, status.removeprefix("owner_")),
        code,
        snapshot(row),
        datetime.fromisoformat(row.request["created_at"]),
        expiration(row),
    )


def lookup(session: Session, id: str, *, lock: bool = False) -> CommandRow:
    if len(id) > 80 or not storable(id):
        raise AuthError("owner_operation_not_found", 404)
    query = select(CommandRow).where(
        CommandRow.id == id, CommandRow.operation.in_(OWNER_OPERATIONS)
    )
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise AuthError("owner_operation_not_found", 404)
    return row


def settle_expired(session: Session, state: RuntimeState, now: datetime, limit: int) -> int:
    """Close elapsed bindings even when their original source process never returns."""
    rows = list(
        session.scalars(
            select(CommandRow)
            .where(
                CommandRow.operation.in_(OWNER_OPERATIONS),
                CommandRow.state.in_(ACTIVE),
                or_(
                    CommandRow.epoch != state.epoch,
                    sql_cast(CommandRow.request["expires_at"].astext, DateTime(timezone=True))
                    <= now,
                ),
            )
            .order_by(CommandRow.sequence)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        loss(
            row,
            "installation_restored" if row.epoch != state.epoch else "owner_operation_expired",
            now,
        )
    return len(rows)


def owns_writer(session: Session, native_id: str, state: RuntimeState, now: datetime) -> bool:
    """The caller holds the physical radio row lock shared with ordinary command claims."""
    return (
        session.scalar(
            select(CommandRow.id)
            .where(
                CommandRow.operation.in_(OWNER_OPERATIONS),
                CommandRow.physical_id == native_id,
                CommandRow.epoch == state.epoch,
                CommandRow.state.in_(ACTIVE[1:]),
                sql_cast(CommandRow.request["expires_at"].astext, DateTime(timezone=True)) > now,
            )
            .limit(1)
        )
        is not None
    )
