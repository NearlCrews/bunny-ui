"""Reserve the highest cost of a run before it starts, and settle the actual cost once."""

from datetime import UTC, datetime

from bunnyui.domain.analysis_runs import (
    Budgets,
    KeyState,
    KeyStatus,
    ProviderSettings,
    Spending,
    SpendingPurpose,
    TurnState,
)
from bunnyui.storage.analysis_tables import AnalysisSettingsRow, AnalysisSpendRow, AnalysisTurnRow
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

# Serializes each change of the settings, and the check of the budgets with its reservation.
ANALYSIS_LOCK = 478033288748


def read_spending(
    session: Session, now: datetime, purpose: SpendingPurpose = SpendingPurpose.QUESTION
) -> Spending:
    """Add up the costs that were settled in this UTC day and month, and every open reservation.

    A question that works across midnight can still spend, so its reservation counts now,
    whenever it started.
    """
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    opened = AnalysisSpendRow.settled_at.is_(None)
    counted = func.coalesce(AnalysisSpendRow.cost, AnalysisSpendRow.reserved)
    today, month = session.execute(
        select(
            func.coalesce(
                func.sum(counted).filter(or_(opened, AnalysisSpendRow.settled_at >= day)), 0
            ),
            func.coalesce(func.sum(counted), 0),
        ).where(
            AnalysisSpendRow.purpose == purpose,
            or_(opened, AnalysisSpendRow.settled_at >= day.replace(day=1)),
        )
    ).one()
    return Spending(int(today), int(month))


def read_settings(row: AnalysisSettingsRow | None) -> ProviderSettings:
    if row is None:
        return ProviderSettings()
    details = row.key_details or {}
    expires = details.get("expires_at")
    return ProviderSettings(
        row.revision,
        row.enabled,
        row.model,
        Budgets(row.run_limit, row.day_limit, row.month_limit),
        KeyStatus(
            KeyState(row.key_state),
            details.get("limit"),
            details.get("remaining"),
            details.get("resets"),
            datetime.fromisoformat(expires) if expires is not None else None,
            details.get("retention_enforced"),
            row.key_checked_at,
        ),
    )


def settle(session: Session, run_id: str, now: datetime) -> None:
    """Replace the reservation of an ended run with its cost, when no request is open.

    A request that left keeps the whole reservation until its cost is known. A settled cost never
    changes, so a later deletion cannot move it to another day.
    """
    turns = session.execute(
        select(AnalysisTurnRow.state, AnalysisTurnRow.cost, AnalysisTurnRow.worst_case).where(
            AnalysisTurnRow.run_id == run_id
        )
    ).all()
    if any(state == TurnState.SENT for state, _cost, _worst in turns):
        return
    cost = sum(
        worst if cost is None else cost for state, cost, worst in turns if state != TurnState.READY
    )
    settle_cost(session, run_id, cost, now)


def settle_cost(session: Session, run_id: str, cost: int, now: datetime) -> None:
    session.execute(
        update(AnalysisSpendRow)
        .where(AnalysisSpendRow.run_id == run_id, AnalysisSpendRow.settled_at.is_(None))
        .values(cost=cost, settled_at=now)
    )
