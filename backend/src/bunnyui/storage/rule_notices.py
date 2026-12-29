"""Raise and close in-app notices, and announce changes that a client should read again."""

from collections.abc import Collection
from datetime import datetime
from uuid import uuid4, uuid7

from bunnyui.storage.rule_tables import RuleNotificationRow, RuleSubjectRow
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

RULES_CHANGED = "rules.changed"
# A notice that a rule asked for. Other kinds report a problem of the engine itself.
RULE_NOTICE = "rule"
# After this many open notices of one rule, further nodes share one summary notice.
MAX_OPEN_NOTICES = 20


def _overflow_key(rule_id: str) -> str:
    return f"overflow:{rule_id}"


def announce(session: Session) -> None:
    """Queue one event that names nothing, because every observer can receive it."""
    queue_work(session, RULES_CHANGED, {}, f"{RULES_CHANGED}:{uuid4()}")


def raise_notice(
    session: Session,
    now: datetime,
    *,
    key: str,
    kind: str,
    severity: str,
    title: str,
    rule_id: str | None = None,
    rule_name: str | None = None,
    run_id: str | None = None,
    node_id: str | None = None,
    node_name: str | None = None,
    source_id: str | None = None,
    source_name: str | None = None,
) -> None:
    """Open a notice, or count another occurrence of the same open one."""

    def open_notice(dedupe_key: str) -> RuleNotificationRow | None:
        return session.scalar(
            select(RuleNotificationRow).where(
                RuleNotificationRow.dedupe_key == dedupe_key,
                RuleNotificationRow.closed_at.is_(None),
            )
        )

    row = open_notice(key)
    if row is None and rule_id is not None and node_id is not None:
        count = session.scalar(
            select(func.count())
            .select_from(RuleNotificationRow)
            .where(RuleNotificationRow.rule_id == rule_id, RuleNotificationRow.closed_at.is_(None))
        )
        if (count or 0) >= MAX_OPEN_NOTICES:
            # Forged senders could otherwise open one notice each.
            _summarize(session, rule_id, (node_id,), True)
            key, node_id, node_name = _overflow_key(rule_id), None, None
            row = open_notice(key)
    if row is not None:
        row.latest_at, row.count = now, row.count + 1
        row.run_id, row.title, row.severity = run_id, title, severity
        return
    session.add(
        RuleNotificationRow(
            id=str(uuid7()),
            dedupe_key=key,
            kind=kind,
            severity=severity,
            title=title,
            rule_id=rule_id,
            rule_name=rule_name,
            run_id=run_id,
            node_id=node_id,
            node_name=node_name,
            source_id=source_id,
            source_name=source_name,
            first_at=now,
            latest_at=now,
            count=1,
        )
    )
    session.flush()


def close_notice(session: Session, key: str, now: datetime) -> None:
    """Close a notice whose cause has ended."""
    session.execute(
        update(RuleNotificationRow)
        .where(RuleNotificationRow.dedupe_key == key, RuleNotificationRow.closed_at.is_(None))
        .values(closed_at=now)
    )


def close_rule_notices(session: Session, rule_id: str, now: datetime) -> None:
    """Close everything that a rule reported, because it stops or begins again."""
    session.execute(
        update(RuleNotificationRow)
        .where(RuleNotificationRow.rule_id == rule_id, RuleNotificationRow.closed_at.is_(None))
        .values(closed_at=now)
    )


def _summarize(session: Session, rule_id: str, node_ids: Collection[str], summarized: bool) -> None:
    session.execute(
        update(RuleSubjectRow)
        .where(RuleSubjectRow.rule_id == rule_id, RuleSubjectRow.subject_id.in_(node_ids))
        .values(summarized=summarized)
    )


def end_notices(session: Session, rule_id: str, subjects: Collection[str], now: datetime) -> None:
    """Close the notices of a rule about nodes or sources whose state changed back."""
    if not subjects:
        return
    rows = session.scalars(
        select(RuleNotificationRow).where(
            RuleNotificationRow.rule_id == rule_id,
            RuleNotificationRow.kind == RULE_NOTICE,
            RuleNotificationRow.closed_at.is_(None),
        )
    ).all()
    ended = [row for row in rows if (row.node_id or row.source_id) in subjects]
    summary = next((row for row in rows if row.dedupe_key == _overflow_key(rule_id)), None)
    if summary is not None:
        _summarize(session, rule_id, subjects, False)
        # The summary names no node, so it ends with the last one that it covers.
        covered = select(RuleSubjectRow.subject_id).where(
            RuleSubjectRow.rule_id == rule_id, RuleSubjectRow.summarized
        )
        if session.scalar(covered.limit(1)) is None:
            ended.append(summary)
    if not ended:
        return
    for row in ended:
        row.closed_at = now
    announce(session)
