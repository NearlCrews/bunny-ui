"""Hand prepared requests to the process that holds the key, and store what came back.

A request is marked as sent and committed before it leaves. After a stop nobody can know
whether it arrived, so it is never sent again, and it counts at its highest possible cost.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from bunnyui.domain.analysis_runs import (
    REQUEST_TIME,
    KeyState,
    KeyStatus,
    ModelError,
    Reply,
    RunState,
    Spending,
    TurnState,
    blocked,
)
from bunnyui.domain.observations import utc_now
from bunnyui.domain.secrets import SealedSecret
from bunnyui.ports.analysis import ModelRequest, SealedProviderKey
from bunnyui.storage.analysis_spending import read_settings, settle
from bunnyui.storage.analysis_tables import AnalysisRunRow, AnalysisSettingsRow, AnalysisTurnRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, undefer

# A request without a result after this time belongs to a process that stopped. One refusal can
# add a wait and a second attempt, and a result can wait a minute for the database.
LOST_AFTER = 2 * REQUEST_TIME + timedelta(seconds=90)


def storable_reply(value: Any) -> Any:
    """Replace the characters that the database cannot store. A reply can contain any text."""
    if isinstance(value, str):
        return value.replace("\x00", " ").encode("utf-8", "replace").decode()
    if isinstance(value, dict):
        entries = cast(dict[Any, Any], value).items()
        return {storable_reply(str(key)): storable_reply(item) for key, item in entries}
    if isinstance(value, list):
        return [storable_reply(item) for item in cast(list[Any], value)]
    return value


def _set_run(
    session: Session, run_id: str, state: RunState, code: str | None, at: datetime | None
) -> None:
    session.execute(
        update(AnalysisRunRow)
        .where(AnalysisRunRow.id == run_id)
        .values(state=state.value, code=code, finished_at=at)
    )


def _locked_state(session: Session, run_id: str) -> str | None:
    return session.scalar(
        select(AnalysisRunRow.state).where(AnalysisRunRow.id == run_id).with_for_update()
    )


def _access_lasts(until: datetime | None, now: datetime) -> bool:
    return until is None or until > now


def _sealed(row: AnalysisSettingsRow | None) -> SealedProviderKey:
    if row is None or row.secret_key_id is None or row.secret_ciphertext is None:
        return SealedProviderKey(row.key_revision if row is not None else 0, KeyState.MISSING.value)
    return SealedProviderKey(
        row.key_revision,
        row.key_state,
        SealedSecret(row.secret_key_id, row.secret_ciphertext),
        row.key_checked_at.astimezone(UTC) if row.key_checked_at is not None else None,
    )


def _outdated(status: KeyStatus, stored: datetime | None) -> bool:
    """Two checks of one key can overlap. At the same moment, the answer that stops more wins."""
    if status.checked_at is None or stored is None:
        return False
    return status.checked_at < stored or (status.checked_at == stored and status.usable)


_WITH_KEY = [undefer(AnalysisSettingsRow.secret_ciphertext)]


class PostgresModelRequests:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def next_request(self) -> ModelRequest | None:
        """Take one request, and commit that it leaves before the caller can send it."""
        with self._database.session() as session:
            now = self._clock()
            found = session.execute(
                select(AnalysisRunRow.id, AnalysisTurnRow.number)
                .join(AnalysisTurnRow, AnalysisTurnRow.run_id == AnalysisRunRow.id)
                .where(
                    AnalysisRunRow.state == RunState.QUEUED.value,
                    AnalysisRunRow.deadline_at > now,
                    # This process cannot read a session or a credential.
                    or_(AnalysisRunRow.access_until.is_(None), AnalysisRunRow.access_until > now),
                    AnalysisTurnRow.state == TurnState.READY.value,
                )
                .order_by(AnalysisRunRow.started_at, AnalysisRunRow.id)
                .limit(1)
                .with_for_update(of=AnalysisRunRow.__table__, skip_locked=True)
            ).one_or_none()
            if found is None:
                return None
            run_id, number = found
            turn = session.get_one(AnalysisTurnRow, (run_id, number), with_for_update=True)
            if turn.state != TurnState.READY.value:
                # Another process took it between the search and this lock.
                return None
            state = session.get_one(RuntimeState, 1)
            # The budgets were reserved at the start, so only the settings can stop it now.
            reason = blocked(
                read_settings(session.get(AnalysisSettingsRow, 1)),
                Spending(),
                now,
                fixture_mode=state.fixture_mode,
            )
            if reason is not None:
                turn.state, turn.cost, turn.code = TurnState.FAILED.value, 0, reason
                _set_run(session, run_id, RunState.FAILED, reason, now)
                session.flush()
                settle(session, run_id, now)
                return None
            turn.state, turn.sent_at = TurnState.SENT.value, now
            _set_run(session, run_id, RunState.ASKING, None, None)
            return ModelRequest(run_id, number, turn.payload, state.fixture_mode)

    def permit(self, request: ModelRequest) -> SealedProviderKey:
        """Check directly before an attempt that it may leave, and return the present key."""
        with self._database.session("REPEATABLE READ") as session:
            now = self._clock()
            run = session.execute(
                select(
                    AnalysisRunRow.state,
                    AnalysisRunRow.code,
                    AnalysisRunRow.deadline_at,
                    AnalysisRunRow.access_until,
                    AnalysisRunRow.model,
                )
                .join(AnalysisTurnRow, AnalysisTurnRow.run_id == AnalysisRunRow.id)
                .where(
                    AnalysisRunRow.id == request.run_id,
                    AnalysisTurnRow.number == request.number,
                    AnalysisTurnRow.state == TurnState.SENT.value,
                )
            ).one_or_none()
            settings = session.get(AnalysisSettingsRow, 1, options=_WITH_KEY)
            if run is None or run.state != RunState.ASKING.value:
                reason = (run.code if run is not None else None) or "canceled"
            elif not _access_lasts(run.access_until, now):
                reason = "analysis_access_changed"
            elif run.deadline_at <= now:
                reason = "analysis_timed_out"
            else:
                current = read_settings(settings)
                reason = blocked(
                    current,
                    Spending(),
                    now,
                    fixture_mode=session.get_one(RuntimeState, 1).fixture_mode,
                )
                if reason is None and run.model != current.model:
                    reason = "analysis_settings_changed"
            if reason is not None:
                raise ModelError(reason, charged=False, sent=False)
            return _sealed(settings)

    def record(self, request: ModelRequest, result: Reply | ModelError) -> None:
        with self._database.session() as session:
            state = _locked_state(session, request.run_id)
            turn = session.get(
                AnalysisTurnRow, (request.run_id, request.number), with_for_update=True
            )
            if state is None or turn is None or turn.state != TurnState.SENT.value:
                # The thread was deleted, or the request already counts as lost.
                return
            now = self._clock()
            if isinstance(result, ModelError) and not result.sent:
                turn.sent_at = None
            else:
                turn.answered_at = now
            if isinstance(result, ModelError):
                turn.state, turn.code = TurnState.FAILED.value, result.code
                turn.cost = turn.worst_case if result.charged else 0
                if state == RunState.ASKING:
                    late = result.code == "analysis_timed_out"
                    ended = RunState.INCOMPLETE if late else RunState.FAILED
                    _set_run(session, request.run_id, ended, result.code, now)
            else:
                turn.state = TurnState.ANSWERED.value
                # A use that the provider did not report costs the most that it can cost.
                turn.cost = turn.worst_case if result.cost is None else result.cost
                turn.input_tokens, turn.output_tokens = result.input_tokens, result.output_tokens
                turn.served_by, turn.generation_id = result.served_by, result.generation_id
                if state == RunState.ASKING:
                    turn.reply = storable_reply(result.message)
                    _set_run(session, request.run_id, RunState.WORKING, None, None)
            session.flush()
            if state != RunState.ASKING or isinstance(result, ModelError):
                settle(session, request.run_id, now)

    def recover(self) -> int:
        """End the runs whose request left with a process that then stopped."""
        with self._database.session() as session:
            now = self._clock()
            lost = session.execute(
                select(AnalysisRunRow.id, AnalysisTurnRow.number)
                .join(AnalysisTurnRow, AnalysisTurnRow.run_id == AnalysisRunRow.id)
                .where(
                    AnalysisTurnRow.state == TurnState.SENT.value,
                    AnalysisTurnRow.sent_at < now - LOST_AFTER,
                )
                .with_for_update(of=AnalysisRunRow.__table__, skip_locked=True)
            ).all()
            for run_id, number in lost:
                turn = session.get_one(AnalysisTurnRow, (run_id, number), with_for_update=True)
                if turn.state != TurnState.SENT.value:
                    # Its result was stored between the search and this lock.
                    continue
                turn.state, turn.code = TurnState.FAILED.value, "model_outcome_unknown"
                turn.cost = turn.worst_case
                session.flush()
                if _locked_state(session, run_id) == RunState.ASKING:
                    _set_run(session, run_id, RunState.FAILED, "model_outcome_unknown", now)
                settle(session, run_id, now)
            return len(lost)

    def sealed_key(self) -> SealedProviderKey:
        with self._database.session("REPEATABLE READ") as session:
            return _sealed(session.get(AnalysisSettingsRow, 1, options=_WITH_KEY))

    def report_key(self, revision: int, status: KeyStatus) -> None:
        with self._database.session() as session:
            row = session.get(AnalysisSettingsRow, 1, with_for_update=True)
            # A key that was replaced during the check keeps its own state.
            if row is None or row.key_revision != revision or row.secret_key_id is None:
                return
            if _outdated(status, row.key_checked_at):
                return
            row.key_checked_at = status.checked_at
            if status.state is KeyState.UNREACHABLE and row.key_state == KeyState.USABLE:
                # An outage says nothing about a key that was checked before.
                return
            row.key_state = status.state.value
            row.key_details = {
                "limit": status.limit,
                "remaining": status.remaining,
                "resets": status.resets,
                "expires_at": status.expires_at.isoformat() if status.expires_at else None,
                "retention_enforced": status.retention_enforced,
            }
