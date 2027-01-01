"""Stop a summary while preserving the cost of any request that could have left."""

from datetime import datetime, timedelta

from bunnyui.domain.analysis_runs import TurnState
from bunnyui.domain.summaries import ACTIVE_SUMMARIES, SUMMARY_HISTORY, SummaryState
from bunnyui.storage.analysis_spending import settle_cost
from bunnyui.storage.message_tables import MessageRow
from bunnyui.storage.summary_tables import (
    SummaryMessageRow,
    SummaryRequestRow,
    SummaryRunRow,
    SummaryScheduleRow,
)
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.orm import Session


def close_summary(row: SummaryRunRow, state: SummaryState, code: str | None, now: datetime) -> None:
    row.state, row.code, row.finished_at = state, code, now


def disable_summary(row: SummaryScheduleRow, code: str | None = None) -> None:
    row.next_at, row.stopped_because = None, code
    row.revision += 1


def stop_summary(
    session: Session, run: SummaryRunRow, state: SummaryState, code: str, now: datetime
) -> None:
    """The caller holds the run lock. Nothing later can write a reply for this run."""
    requests = session.execute(
        select(SummaryRequestRow.state, SummaryRequestRow.worst_case, SummaryRequestRow.cost).where(
            SummaryRequestRow.run_id == run.id
        )
    ).all()
    cost = sum(worst if state == TurnState.SENT else spent or 0 for state, worst, spent in requests)
    settle_cost(session, run.id, cost, now)
    session.execute(delete(SummaryRequestRow).where(SummaryRequestRow.run_id == run.id))
    run.result = None
    close_summary(run, state, code, now)


def stop_schedule_runs(session: Session, schedule_id: str, now: datetime, code: str) -> None:
    rows = session.scalars(
        select(SummaryRunRow)
        .where(SummaryRunRow.schedule_id == schedule_id, SummaryRunRow.state.in_(ACTIVE_SUMMARIES))
        .order_by(SummaryRunRow.id)
        .with_for_update()
    ).all()
    for row in rows:
        stop_summary(session, row, SummaryState.STOPPED, code, now)


def revoke_summary_access(session: Session, now: datetime, actor: str | None = None) -> None:
    """End the work of a revoked credential without tying an owner's schedule to sign-in."""
    scope = (
        SummaryScheduleRow.owner.startswith("credential:")
        if actor is None
        else SummaryScheduleRow.owner == actor
    )
    for row in session.scalars(
        select(SummaryScheduleRow)
        .where(scope, SummaryScheduleRow.next_at.is_not(None))
        .order_by(SummaryScheduleRow.id)
        .with_for_update()
    ):
        disable_summary(row, "summary_access_changed")
        stop_schedule_runs(session, row.id, now, "summary_access_changed")


def restore_schedules(session: Session, now: datetime) -> None:
    # Even a ready request in the backup can have left after it was made. The
    # restore path settles all open spending at its full reservation first.
    for row in session.scalars(
        select(SummaryScheduleRow).order_by(SummaryScheduleRow.id).with_for_update()
    ):
        if row.next_at is not None:
            disable_summary(row, "summary_restored")
        stop_schedule_runs(session, row.id, now, "summary_restored")


def update_summary_expiries(
    session: Session, now: datetime, cutoff: datetime, old_days: int, new_days: int
) -> None:
    """Keep summary copies within the saved text window, including pending requests."""
    runs = SummaryRunRow
    covered = (
        select(SummaryMessageRow.run_id, func.min(MessageRow.at).label("oldest"))
        .join(MessageRow, MessageRow.id == SummaryMessageRow.message_id)
        .group_by(SummaryMessageRow.run_id)
        .subquery()
    )
    new = func.least(runs.created_at + SUMMARY_HISTORY, covered.c.oldest + timedelta(days=new_days))
    old = func.least(runs.created_at + SUMMARY_HISTORY, covered.c.oldest + timedelta(days=old_days))
    deadline = case(
        (covered.c.oldest <= cutoff, func.least(runs.expires_at, new, now)),
        (runs.expires_at == old, new),
        else_=func.least(runs.expires_at, new),
    )
    session.execute(
        update(runs)
        .where(runs.id == covered.c.run_id, runs.expires_at > now)
        .values(expires_at=deadline)
    )


def sweep_finalized_summaries(session: Session, now: datetime) -> None:
    """Remove a bounded batch of expired content, then retain only its history."""
    runs = SummaryRunRow
    finished = runs.finished_at.is_not(None)
    expired = runs.expires_at <= now
    requests = select(SummaryRequestRow.run_id).where(SummaryRequestRow.run_id == runs.id)
    ids = session.scalars(
        select(runs.id)
        .where(finished, expired, or_(runs.result.is_not(None), requests.exists()))
        .order_by(runs.expires_at, runs.id)
        .limit(200)
        .with_for_update(skip_locked=True)
    ).all()
    if ids:
        session.execute(delete(SummaryRequestRow).where(SummaryRequestRow.run_id.in_(ids)))
        session.execute(
            update(runs)
            .where(runs.id.in_(ids))
            .values(result=None, state=SummaryState.EXPIRED, code="summary_expired")
        )
    old = (
        select(runs.id)
        .where(finished, runs.created_at <= now - SUMMARY_HISTORY)
        .order_by(runs.created_at, runs.id)
        .limit(200)
        .with_for_update(skip_locked=True)
    )
    session.execute(delete(runs).where(runs.id.in_(old)))
