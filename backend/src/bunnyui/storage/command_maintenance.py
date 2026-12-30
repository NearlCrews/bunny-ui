"""Bounded command expiry, ownership-loss settlement, and metadata retention."""

from collections.abc import Callable
from datetime import datetime, timedelta

from bunnyui.domain.command_routing import CommandError, require_range
from bunnyui.domain.commands import IN_FLIGHT_STATES, WAITING_STATES, settle_lost_dispatch
from bunnyui.storage.command_codec import decode_command, write_progress
from bunnyui.storage.command_tables import CommandRow, CommandTextRow
from bunnyui.storage.command_transactions import ACTIVE_COMMANDS as _ACTIVE
from bunnyui.storage.command_transactions import close_unsendable as _close_unsendable
from bunnyui.storage.command_transactions import lock_commands as _lock_commands
from bunnyui.storage.command_transactions import lock_radio as _lock_radio
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_operations import settle_expired
from bunnyui.storage.source_tables import (
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from sqlalchemy import ColumnElement, DateTime, and_, cast, delete, or_, select

# The same limit after which command readiness and coverage stop trusting a source's report.
OWNER_SILENCE = timedelta(seconds=90)
_OWNING_STATES = ("connected", "limited")


def _owner_is_live(now: datetime) -> ColumnElement[bool]:
    """Check that the session that dispatched a command can still settle it.

    The dispatch is itself a sign of life. A report from before it describes the time before
    the session was ready, and the first report of a session can reach this table later than
    its first dispatch. Anything missing or unknown means that the owner is not live.
    """
    since, until = now - OWNER_SILENCE, now + OWNER_SILENCE
    return (
        select(SourceConfigurationRow.id)
        .join(
            SourceGenerationRow,
            and_(
                SourceGenerationRow.source_id == SourceConfigurationRow.id,
                SourceGenerationRow.generation == SourceConfigurationRow.generation,
            ),
        )
        .outerjoin(
            SourceHealthRow,
            and_(
                SourceHealthRow.id == SourceConfigurationRow.id,
                SourceHealthRow.generation == SourceConfigurationRow.generation,
            ),
        )
        .where(
            SourceConfigurationRow.id == CommandRow.source_id,
            SourceConfigurationRow.generation == CommandRow.dispatch_generation,
            SourceConfigurationRow.settings["enabled"].as_boolean().is_(True),
            SourceGenerationRow.revision == SourceConfigurationRow.revision,
            or_(
                SourceHealthRow.id.is_(None),
                SourceHealthRow.occurred_at < CommandRow.dispatched_at,
                SourceHealthRow.payload["state"].astext.in_(_OWNING_STATES),
            ),
            or_(
                CommandRow.dispatched_at.between(since, until),
                SourceHealthRow.occurred_at.between(since, until),
            ),
        )
        .correlate(CommandRow)
        .exists()
    )


def sweep_commands(database: Database, clock: Callable[[], datetime], limit: int = 100) -> int:
    """Settle expired or abandoned work even when its source never starts again.

    This never ends the response period of a live owner. Only that process knows whether it
    already received a reply, so it records its evidence and then ends the period itself.
    """
    require_range(limit, 1, 100, "invalid_page_limit")
    with database.session() as session:
        state = session.scalar(
            select(RuntimeState).where(RuntimeState.id == 1).with_for_update(read=True)
        )
        if state is None:
            raise CommandError("runtime_state_unavailable", 503)
        now = clock()
        waiting = CommandRow.state.in_([value.value for value in WAITING_STATES])
        inflight = CommandRow.state.in_([value.value for value in IN_FLIGHT_STATES])
        lost = and_(inflight, ~_owner_is_live(now))
        candidates = list(
            session.execute(
                select(CommandRow.id, CommandRow.source_id, CommandRow.physical_id)
                .where(
                    or_(
                        and_(_ACTIVE, CommandRow.epoch != state.epoch),
                        and_(
                            waiting,
                            cast(CommandRow.request["expires_at"].astext, DateTime(timezone=True))
                            <= now,
                        ),
                        lost,
                    )
                )
                .order_by(CommandRow.sequence)
                .limit(limit)
            )
        )
        session.scalars(
            select(SourceConfigurationRow.id)
            .where(SourceConfigurationRow.id.in_(sorted({row.source_id for row in candidates})))
            .order_by(SourceConfigurationRow.id)
            .with_for_update(read=True)
        ).all()
        for physical_id in sorted({row.physical_id for row in candidates}):
            _lock_radio(session, physical_id)
        changed = 0
        if candidates:
            ids = [row.id for row in candidates]
            rows = _lock_commands(session, CommandRow.id.in_(ids), _ACTIVE)
            # Check the ownership again, because it can have changed before the locks.
            still_lost = select(CommandRow.id).where(CommandRow.id.in_(ids), lost)
            lost_ids = set(session.scalars(still_lost))
            for row in rows:
                command = decode_command(row)
                at = max(now, command.changed_at)
                if command.dispatch is None:
                    updated = _close_unsendable(row, command, state.epoch, at)
                elif row.epoch != state.epoch or row.id in lost_ids:
                    updated = settle_lost_dispatch(
                        command,
                        lost_generation=command.dispatch.generation,
                        at=at,
                    )
                else:
                    updated = command
                if updated is not command:
                    write_progress(row, updated)
                    changed += 1
        changed += settle_expired(session, state, now, limit)
        # History is metadata-only and follows the existing ninety-day detail policy.
        expired = list(
            session.scalars(
                select(CommandRow.id)
                .where(
                    ~_ACTIVE,
                    CommandRow.changed_at < now - timedelta(days=90),
                )
                .order_by(CommandRow.sequence)
                .limit(limit)
            )
        )
        if expired:
            session.execute(
                delete(CommandRow).where(
                    CommandRow.id.in_(expired),
                    ~_ACTIVE,
                    CommandRow.changed_at < now - timedelta(days=90),
                )
            )
        # Clean up any text left behind by earlier versions.
        session.execute(
            delete(CommandTextRow).where(
                CommandTextRow.command_id.not_in(select(CommandRow.id).where(waiting))
            )
        )
        return changed + len(expired)
