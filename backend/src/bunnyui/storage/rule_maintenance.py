"""Remove expired rule input and run history in small batches."""

from datetime import datetime, timedelta

from bunnyui.domain.rule_events import EVENT_KEY_LIFETIME, MESSAGE_LIFETIME
from bunnyui.storage.rule_tables import (
    RuleAttemptRow,
    RuleCooldownRow,
    RuleMessageInputRow,
    RuleNotificationRow,
    RuleRunRow,
    RuleSignalRow,
)
from sqlalchemy import ColumnElement, delete, select, tuple_
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import InstrumentedAttribute, Session

HISTORY_LIFETIME = timedelta(days=90)
BATCH = 500


def _remove(session: Session, key: InstrumentedAttribute[str], expired: ColumnElement[bool]) -> int:
    ids = select(key).where(expired).limit(BATCH)
    result = session.execute(delete(key.table).where(key.in_(ids)))
    return result.rowcount if isinstance(result, CursorResult) else 0


def sweep_rules(session: Session, now: datetime) -> int:
    """Delete one batch of each kind, and return the size of the largest one."""
    return max(
        _remove(
            session,
            RuleMessageInputRow.receipt_id,
            RuleMessageInputRow.created_at < now - MESSAGE_LIFETIME,
        ),
        _remove(session, RuleSignalRow.key, RuleSignalRow.processed_at < now - EVENT_KEY_LIFETIME),
        # A run removes its link from each attempt, so remove the attempts first.
        _remove(session, RuleAttemptRow.id, RuleAttemptRow.at < now - HISTORY_LIFETIME),
        _remove(session, RuleRunRow.id, RuleRunRow.started_at < now - HISTORY_LIFETIME),
        _remove(
            session,
            RuleNotificationRow.id,
            RuleNotificationRow.latest_at < now - HISTORY_LIFETIME,
        ),
        _expired_cooldowns(session, now),
    )


def _expired_cooldowns(session: Session, now: datetime) -> int:
    cooldown = RuleCooldownRow
    expired = cooldown.until < now
    batch = select(cooldown.rule_id, cooldown.key).where(expired).limit(BATCH)
    result = session.execute(
        delete(cooldown)
        .where(tuple_(cooldown.rule_id, cooldown.key).in_(batch), expired)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount if isinstance(result, CursorResult) else 0
