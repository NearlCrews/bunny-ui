"""Remove the recorded radio settings that no calculation can reach any more."""

from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.source_tables import SourceSettingsRow
from sqlalchemy import delete, exists, select, tuple_
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, aliased


def retire_settings_history(session: Session, limit: int) -> int:
    """Delete one batch of old records, and return its size.

    The record that applied when the retained detail begins stays, however old it is.
    """
    floor = session.scalar(select(MaintenanceStateRow.detail_floor))
    if floor is None:
        return 0
    row, later = SourceSettingsRow, aliased(SourceSettingsRow)
    superseded = (
        select(row.source_id, row.since)
        .where(
            exists().where(
                later.source_id == row.source_id, later.since > row.since, later.since <= floor
            )
        )
        .limit(limit)
    )
    result = session.execute(
        delete(row)
        .where(tuple_(row.source_id, row.since).in_(superseded))
        .execution_options(synchronize_session=False)
    )
    return result.rowcount if isinstance(result, CursorResult) else 0
