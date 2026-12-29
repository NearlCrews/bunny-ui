"""Shared transaction locking and immutable-request guards for command persistence."""

from datetime import datetime
from uuid import UUID

from bunnyui.domain.command_routing import CommandError
from bunnyui.domain.commands import IN_FLIGHT_STATES, WAITING_STATES, Command, expire, reject
from bunnyui.storage.command_tables import CommandRadioPacingRow, CommandRow
from bunnyui.storage.models import RuntimeState
from sqlalchemy import ColumnElement, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

ACTIVE_COMMANDS = CommandRow.state.in_([state.value for state in WAITING_STATES | IN_FLIGHT_STATES])
WAITING_COMMANDS = CommandRow.state.in_([state.value for state in WAITING_STATES])


def live_state(session: Session, epoch: str) -> RuntimeState:
    """Hold the epoch and the pause until commit, and refuse work from before a restore."""
    state = session.scalar(
        select(RuntimeState).where(RuntimeState.id == 1).with_for_update(read=True)
    )
    if state is None:
        raise CommandError("runtime_state_unavailable", 503)
    if str(state.epoch) != epoch:
        raise CommandError("command_restore_epoch", 409)
    return state


def lock_radio(session: Session, physical_id: str) -> CommandRadioPacingRow:
    session.execute(
        insert(CommandRadioPacingRow).values(physical_id=physical_id).on_conflict_do_nothing()
    )
    return session.scalars(
        select(CommandRadioPacingRow)
        .where(CommandRadioPacingRow.physical_id == physical_id)
        .with_for_update()
    ).one()


def lock_commands(
    session: Session, *criteria: ColumnElement[bool], limit: int | None = None
) -> list[CommandRow]:
    """Lock commands in one statement, because a second one could break the lock order."""
    return list(
        session.scalars(
            select(CommandRow)
            .where(*criteria)
            .order_by(CommandRow.sequence)
            .limit(limit)
            .with_for_update()
        )
    )


def close_unsendable(row: CommandRow, command: Command, epoch: UUID, now: datetime) -> Command:
    """End a waiting command that can no longer be sent, or return it unchanged."""
    if now >= command.request.expires_at:
        return expire(command, now)
    if row.epoch != epoch:
        # The backup does not show whether this command was sent after it was taken.
        return reject(command, "installation_restored", now)
    return command
