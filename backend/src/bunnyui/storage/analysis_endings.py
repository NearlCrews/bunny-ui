"""End questions from outside of their normal steps: a cancel, a lost access, or a restore."""

from datetime import datetime

from bunnyui.domain.analysis_runs import ACTIVE, RunState, TurnState
from bunnyui.storage.analysis_spending import settle
from bunnyui.storage.analysis_tables import (
    AnalysisRunRow,
    AnalysisSettingsRow,
    AnalysisSpendRow,
    AnalysisThreadRow,
    AnalysisTurnRow,
)
from bunnyui.storage.summary_endings import restore_schedules
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

ACTIVE_STATES = tuple(state.value for state in ACTIVE)
ACCESS_CHANGED = "analysis_access_changed"


def finish(row: AnalysisRunRow, state: RunState, code: str | None, now: datetime) -> None:
    row.state, row.code, row.finished_at, row.leased_until = state.value, code, now, None


def drop_ready(session: Session, run_id: str, code: str) -> None:
    """A request that did not leave never leaves after this, and it costs nothing."""
    session.execute(
        update(AnalysisTurnRow)
        .where(AnalysisTurnRow.run_id == run_id, AnalysisTurnRow.state == TurnState.READY.value)
        .values(state=TurnState.FAILED.value, cost=0, code=code)
    )


def end_access(session: Session, now: datetime, actor: str | None = None) -> None:
    """End the open questions of a caller, or of everyone, with the revocation of their access.

    A request that already left keeps its reservation until its cost is known.
    """
    owned = () if actor is None else (AnalysisRunRow.actor_id == actor,)
    rows = session.scalars(
        select(AnalysisRunRow)
        .where(AnalysisRunRow.state.in_(ACTIVE_STATES), *owned)
        .order_by(AnalysisRunRow.id)
        .with_for_update()
    ).all()
    for row in rows:
        finish(row, RunState.FAILED, ACCESS_CHANGED, now)
        drop_ready(session, row.id, ACCESS_CHANGED)
        settle(session, row.id, now)


def end_restored(session: Session, now: datetime) -> None:
    """Send nothing that a backup contains, because it can have left after the backup.

    What was spent since then is unknown too, so the provider stays off until an administrator
    turns it on. Every process is stopped while this runs.
    """
    open_turns = (TurnState.READY.value, TurnState.SENT.value)
    started = select(AnalysisRunRow.id).where(AnalysisRunRow.state != RunState.DRAFT.value)
    session.execute(
        update(AnalysisTurnRow)
        .where(AnalysisTurnRow.run_id.in_(started), AnalysisTurnRow.state.in_(open_turns))
        .values(
            state=TurnState.FAILED.value,
            cost=AnalysisTurnRow.worst_case,
            code="model_outcome_unknown",
        )
        .execution_options(synchronize_session=False)
    )
    session.execute(
        update(AnalysisRunRow)
        .where(AnalysisRunRow.state.in_(ACTIVE_STATES))
        .values(
            state=RunState.FAILED.value,
            code="analysis_restored",
            finished_at=now,
            leased_until=None,
        )
        .execution_options(synchronize_session=False)
    )
    session.execute(
        update(AnalysisSpendRow)
        .where(AnalysisSpendRow.settled_at.is_(None))
        .values(cost=AnalysisSpendRow.reserved, settled_at=now)
        .execution_options(synchronize_session=False)
    )
    restore_schedules(session, now)
    session.execute(delete(AnalysisRunRow).where(AnalysisRunRow.state == RunState.DRAFT.value))
    session.execute(
        delete(AnalysisThreadRow).where(
            ~select(AnalysisRunRow.id)
            .where(AnalysisRunRow.thread_id == AnalysisThreadRow.id)
            .exists()
        )
    )
    session.execute(
        update(AnalysisSettingsRow)
        .where(AnalysisSettingsRow.enabled.is_(True))
        .values(enabled=False, revision=AnalysisSettingsRow.revision + 1)
        .execution_options(synchronize_session=False)
    )
