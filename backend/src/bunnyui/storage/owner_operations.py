"""Private receipt representation and expiry rules within the shared radio command queue."""

from datetime import datetime, timedelta
from typing import Any, cast

from bunnyui.domain.auth import AuthError
from bunnyui.domain.owner_management import (
    OWNER_CHANGES,
    OWNER_OPERATIONS,
    REMOTE_EXCHANGE_SECONDS,
    SETTING_ACTIONS,
    OwnerAction,
    OwnerOperation,
    OwnerSnapshot,
    OwnerState,
    RadioSetting,
    SettingReading,
)
from bunnyui.domain.setting_forms import explain, value_text
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.sql_workspace import storable
from sqlalchemy import ColumnElement, DateTime, String, case, column, or_, select, table
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import Session

RESTARTING = "owner_restarting"
SETTINGS: dict[str, RadioSetting] = {
    f"owner_{action}": setting for setting, actions in SETTING_ACTIONS.items() for action in actions
}
ACTIVE = ("owner_queued", "owner_reading", "owner_writing", "owner_checking", RESTARTING)
WRITE_POSSIBLE = ("owner_writing", "owner_checking", RESTARTING)
DEADLINE = timedelta(seconds=60)
# A request over the mesh also waits its turn on the radio.
REMOTE_DEADLINE = timedelta(seconds=REMOTE_EXCHANGE_SECONDS + 50)
# The tested firmware restarts seven seconds after it saved a change. An earlier read could
# still come from before the restart.
RESTART_DELAY = timedelta(seconds=10)
# The radio starts, its port returns, and the connection reads the whole configuration again.
RESTART_LIFE = timedelta(minutes=3)
SNAPSHOT_LIFE = timedelta(minutes=5)
GRANTS = table("owner_management_actor", column("actor", String))


def permitted(session: Session, actor: str) -> bool:
    return session.scalar(select(GRANTS.c.actor).where(GRANTS.c.actor == actor)) is not None


def expiration(row: CommandRow) -> datetime:
    if row.state == RESTARTING:
        return row.changed_at + RESTART_LIFE
    return datetime.fromisoformat(row.request["expires_at"])


def _expires() -> ColumnElement[datetime]:
    return case(
        (CommandRow.state == RESTARTING, CommandRow.changed_at + RESTART_LIFE),
        else_=sql_cast(CommandRow.request["expires_at"].astext, DateTime(timezone=True)),
    )


def generation(row: CommandRow) -> int:
    """The connection that read the evidence. After a restart it is a later one."""
    saved: dict[str, Any] = row.evidence[0] if row.evidence else {}
    return saved.get("generation", row.request["generation"])


def _lost_state(row: CommandRow, code: str) -> str:
    # A backup may precede dispatch even if the real radio was written after that backup.
    if row.state in WRITE_POSSIBLE or (
        code == "installation_restored" and row.operation in OWNER_CHANGES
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


def saved_value(item: dict[str, Any]) -> str | int | None:
    """The value of a request or a reading. Version 0.1.5 saved a name under its own key."""
    return item.get("value", item.get("long_name"))


def _blocked(row: CommandRow) -> str | None:
    item = row.evidence[0]
    return item.get("blocked", item.get("rename_blocked_reason"))


def reading(row: CommandRow | None, zero: int | None = None) -> SettingReading | None:
    if row is None or not row.evidence or (value := saved_value(row.evidence[0])) is None:
        return None
    item = row.evidence[0]
    return SettingReading(
        value,
        value_text(SETTINGS[row.operation], value, zero),
        item["revision"],
        datetime.fromisoformat(item["read_at"]),
        explain(_blocked(row)),
    )


def snapshot(row: CommandRow | None) -> OwnerSnapshot | None:
    """The reading of a name, in the shape that version 0.1.4 introduced."""
    if row is None or SETTINGS[row.operation] != "name" or (saved := reading(row)) is None:
        return None
    return OwnerSnapshot(str(saved.value), saved.revision, saved.read_at, _blocked(row))


def operation(row: CommandRow, state: RuntimeState, now: datetime) -> OwnerOperation:
    status, code = effective(row, state, now)
    return OwnerOperation(
        row.id,
        row.target_id,
        row.source_id,
        cast(OwnerAction, row.operation.removeprefix("owner_")),
        cast(OwnerState, status.removeprefix("owner_")),
        code,
        snapshot(row),
        datetime.fromisoformat(row.request["created_at"]),
        expiration(row),
        SETTINGS[row.operation],
        row.operation in OWNER_CHANGES,
        explain(code),
        reading(row),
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
                    _expires() <= now,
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


def owns_writer(
    session: Session,
    native_id: str,
    state: RuntimeState,
    now: datetime,
    *,
    local_only: bool = False,
) -> bool:
    """The caller holds the physical radio row lock shared with ordinary command claims.

    An exchange with a radio beyond the connected one mostly waits. Ordinary commands may leave
    meanwhile, and `local_only` ignores such an exchange for them.
    """
    return (
        session.scalar(
            select(CommandRow.id)
            .where(
                CommandRow.operation.in_(OWNER_OPERATIONS),
                CommandRow.physical_id == native_id,
                CommandRow.epoch == state.epoch,
                CommandRow.state.in_(ACTIVE[1:]),
                _expires() > now,
                *([~CommandRow.request.has_key("remote")] if local_only else []),
            )
            .limit(1)
        )
        is not None
    )


def is_any_active(session: Session, now: datetime) -> bool:
    """Whether a request to any radio waits or runs, which a restart would cut off."""
    return (
        session.scalar(
            select(CommandRow.id)
            .where(
                CommandRow.operation.in_(OWNER_OPERATIONS),
                CommandRow.epoch == session.get_one(RuntimeState, 1).epoch,
                CommandRow.state.in_(ACTIVE),
                _expires() > now,
            )
            .limit(1)
        )
        is not None
    )
