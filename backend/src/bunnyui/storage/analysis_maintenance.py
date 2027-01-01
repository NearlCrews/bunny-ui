"""Remove expired threads with what left for them, and other records that passed their age."""

from datetime import datetime, timedelta

from bunnyui.domain.analysis_runs import PREVIEW_LIFETIME, RunState
from bunnyui.domain.weather import WEATHER_LIFETIME
from bunnyui.storage.analysis_tables import AnalysisRunRow, AnalysisSpendRow, AnalysisThreadRow
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.source_settings import retire_settings_history
from bunnyui.storage.weather_tables import WeatherBatchRow
from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import InstrumentedAttribute, Session

BATCH = 200
SPENDING_LIFETIME = timedelta(days=400)
AUDIT_LIFETIME = timedelta(days=365)


def sweep_analysis(session: Session, now: datetime) -> int:
    """Delete one batch of each kind, and return the size of the largest one.

    A deleted thread takes its runs, its evidence, and the requests that it sent with it.
    """
    return max(
        _remove(
            session,
            AnalysisThreadRow,
            AnalysisThreadRow.id,
            AnalysisThreadRow.expires_at <= now,
        ),
        _remove(
            session,
            AnalysisRunRow,
            AnalysisRunRow.id,
            AnalysisRunRow.state == RunState.DRAFT.value,
            AnalysisRunRow.created_at <= now - PREVIEW_LIFETIME,
        ),
        _remove(
            session,
            AnalysisSpendRow,
            AnalysisSpendRow.run_id,
            AnalysisSpendRow.started_at < now - SPENDING_LIFETIME,
        ),
        _remove(
            session,
            WeatherBatchRow,
            WeatherBatchRow.id,
            WeatherBatchRow.until < now - WEATHER_LIFETIME,
        ),
        _remove(session, AuditRow, AuditRow.id, AuditRow.occurred_at < now - AUDIT_LIFETIME),
        retire_settings_history(session, BATCH),
    )


def _remove(
    session: Session,
    table: type,
    key: InstrumentedAttribute[str],
    *expired: ColumnElement[bool],
) -> int:
    batch = select(key).where(*expired).limit(BATCH)
    # The condition is repeated, because a question can extend its thread in the meantime.
    result = session.execute(
        delete(table)
        .where(key.in_(batch.scalar_subquery()), *expired)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount if isinstance(result, CursorResult) else 0
