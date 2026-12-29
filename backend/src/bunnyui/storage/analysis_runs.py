"""Store question threads and move their runs forward, one committed step at a time.

A run belongs to one process at each moment. The app prepares requests and checks replies.
The connectors process sends a prepared request once. A stop between two steps leaves a state
from which the next process continues, or ends the run at its highest possible cost.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid7

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_answers import Answer
from bunnyui.domain.analysis_codec import from_json, to_json
from bunnyui.domain.analysis_evidence import Evidence
from bunnyui.domain.analysis_runs import (
    MAX_ACTIVE_RUNS,
    MAX_DRAFTS,
    MAX_OWN_ACTIVE_RUNS,
    MAX_THREAD_RUNS,
    MAX_THREADS,
    PREVIEW_LIFETIME,
    RUN_TIME,
    THREAD_LIFETIME,
    Budgets,
    KeyState,
    NextStep,
    ProviderSettings,
    Run,
    RunScope,
    RunState,
    Thread,
    ThreadSummary,
    Turn,
    TurnState,
)
from bunnyui.domain.auth import AuthError
from bunnyui.domain.observations import utc_now
from bunnyui.domain.outbound import Aliases, AliasKind, KnownName
from bunnyui.domain.secrets import SealedSecret
from bunnyui.ports.analysis import Draft, Standing
from bunnyui.storage.analysis_endings import (
    ACCESS_CHANGED,
    ACTIVE_STATES,
    drop_ready,
    end_restored,
    finish,
)
from bunnyui.storage.analysis_names import read_labels, read_names
from bunnyui.storage.analysis_spending import (
    ANALYSIS_LOCK,
    read_settings,
    read_spending,
    settle,
)
from bunnyui.storage.analysis_tables import (
    AnalysisRunRow,
    AnalysisSettingsRow,
    AnalysisSpendRow,
    AnalysisThreadRow,
    AnalysisTurnRow,
)
from bunnyui.storage.audited_changes import change_once, record_audit
from bunnyui.storage.auth import access_until
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.summary_endings import sweep_finalized_summaries
from bunnyui.storage.weather import storage_limited, weather_offered
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

LEASE = timedelta(seconds=90)
MAX_ATTEMPTS = 3
RUNNER = "analysis-runner"


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _time(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _turn(row: AnalysisTurnRow) -> Turn:
    return Turn(
        row.number,
        TurnState(row.state),
        row.payload,
        row.worst_case,
        row.cost,
        row.code,
        row.reply,
        row.input_tokens,
        row.output_tokens,
        row.served_by,
        row.generation_id,
        _utc(row.sent_at),
        _utc(row.answered_at),
    )


def _run(session: Session, row: AnalysisRunRow) -> Run:
    turns = session.scalars(
        select(AnalysisTurnRow)
        .where(AnalysisTurnRow.run_id == row.id)
        .order_by(AnalysisTurnRow.number)
    )
    return Run(
        row.id,
        row.thread_id,
        row.position,
        RunState(row.state),
        row.code,
        row.actor_id,
        row.question,
        row.asked,
        row.removed,
        from_json(RunScope, row.scope),
        row.model,
        row.reserved,
        _time(row.created_at),
        _utc(row.started_at),
        _utc(row.deadline_at),
        _utc(row.finished_at),
        from_json(Evidence, row.evidence),
        from_json(Answer, row.answer) if row.answer is not None else None,
        tuple(row.problems),
        row.tool_calls,
        row.repairs,
        row.attempts,
        tuple(_turn(turn) for turn in turns),
    )


def _aliases(row: AnalysisThreadRow) -> Aliases:
    return Aliases({(kind, id): alias for kind, id, alias in row.aliases})  # pyright: ignore[reportArgumentType]


def _alias_list(aliases: Aliases) -> list[list[str]]:
    return [[kind, id, alias] for (kind, id), alias in aliases.given.items()]


def _thread(session: Session, row: AnalysisThreadRow) -> Thread:
    runs = session.scalars(
        select(AnalysisRunRow)
        .where(AnalysisRunRow.thread_id == row.id, AnalysisRunRow.state != RunState.DRAFT.value)
        .order_by(AnalysisRunRow.position)
    ).all()
    return Thread(
        row.id,
        row.owner,
        _time(row.created_at),
        _time(row.updated_at),
        _time(row.expires_at),
        _aliases(row),
        tuple(_run(session, run) for run in runs),
    )


def _lock(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": ANALYSIS_LOCK})


class PostgresAnalysisRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    @staticmethod
    def _state(session: Session) -> RuntimeState:
        state = session.get(RuntimeState, 1)
        if state is None:
            raise AnalysisError("runtime_state_unavailable", 503)
        return state

    def _standing(self, session: Session, now: datetime) -> Standing:
        return Standing(
            read_settings(session.get(AnalysisSettingsRow, 1)),
            read_spending(session, now),
            self._state(session).fixture_mode,
            now,
            storage_limited(session),
            weather_offered(session),
        )

    def standing(self) -> Standing:
        with self._database.session("REPEATABLE READ") as session:
            return self._standing(session, self._clock())

    def names(self) -> tuple[KnownName, ...]:
        with self._database.session("REPEATABLE READ") as session:
            return read_names(session)

    def labels(self, aliases: Aliases) -> dict[tuple[AliasKind, str], str]:
        """Return the present name of each subject. A subject that is gone has none."""
        with self._database.session("REPEATABLE READ") as session:
            return read_labels(session, aliases)

    # Threads. Another caller's thread does not exist for this one.

    def _own_thread(
        self, session: Session, owner: str, thread_id: str, *, lock: bool = False
    ) -> AnalysisThreadRow:
        query = select(AnalysisThreadRow).where(
            AnalysisThreadRow.id == thread_id,
            AnalysisThreadRow.owner == owner,
            AnalysisThreadRow.expires_at > self._clock(),
        )
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise AnalysisError("analysis_thread_not_found", 404)
        return row

    def _own_run(self, session: Session, owner: str, run_id: str) -> AnalysisRunRow:
        """Lock a run. Its thread is locked first, in the order that a deletion uses."""
        thread_id = session.scalar(
            select(AnalysisRunRow.thread_id).where(AnalysisRunRow.id == run_id)
        )
        if thread_id is None:
            raise AnalysisError("analysis_run_not_found", 404)
        try:
            self._own_thread(session, owner, thread_id, lock=True)
        except AnalysisError:
            raise AnalysisError("analysis_run_not_found", 404) from None
        row = session.get(AnalysisRunRow, run_id, with_for_update=True)
        if row is None:
            raise AnalysisError("analysis_run_not_found", 404)
        return row

    def threads(self, owner: str) -> tuple[ThreadSummary, ...]:
        with self._database.session("REPEATABLE READ") as session:
            started = AnalysisRunRow.state != RunState.DRAFT.value
            counts = (
                select(
                    AnalysisRunRow.thread_id,
                    func.count().label("runs"),
                    func.min(AnalysisRunRow.position).label("first"),
                    func.max(AnalysisRunRow.position).label("last"),
                )
                .where(started)
                .group_by(AnalysisRunRow.thread_id)
                .subquery()
            )
            rows = session.execute(
                select(AnalysisThreadRow, counts.c.runs, counts.c.first, counts.c.last)
                .join(counts, counts.c.thread_id == AnalysisThreadRow.id)
                .where(
                    AnalysisThreadRow.owner == owner,
                    AnalysisThreadRow.expires_at > self._clock(),
                )
                .order_by(AnalysisThreadRow.updated_at.desc(), AnalysisThreadRow.id)
                .limit(MAX_THREADS)
            ).all()
            ids = [row.id for row, *_ in rows]
            runs = {
                (thread_id, position): (question, state)
                for thread_id, position, question, state in session.execute(
                    select(
                        AnalysisRunRow.thread_id,
                        AnalysisRunRow.position,
                        AnalysisRunRow.question,
                        AnalysisRunRow.state,
                    ).where(AnalysisRunRow.thread_id.in_(ids))
                )
            }
            return tuple(
                ThreadSummary(
                    row.id,
                    runs[row.id, first][0],
                    RunState(runs[row.id, last][1]),
                    count,
                    _time(row.created_at),
                    _time(row.updated_at),
                    _time(row.expires_at),
                )
                for row, count, first, last in rows
            )

    def thread(self, owner: str, thread_id: str) -> Thread:
        with self._database.session("REPEATABLE READ") as session:
            return _thread(session, self._own_thread(session, owner, thread_id))

    def run(self, owner: str, run_id: str) -> tuple[Thread, Run]:
        with self._database.session("REPEATABLE READ") as session:
            row = session.get(AnalysisRunRow, run_id)
            if row is None:
                raise AnalysisError("analysis_run_not_found", 404)
            try:
                thread = _thread(session, self._own_thread(session, owner, row.thread_id))
            except AnalysisError:
                raise AnalysisError("analysis_run_not_found", 404) from None
            return thread, _run(session, row)

    def delete_thread(self, owner: str, thread_id: str, actor: str) -> None:
        with self._database.session() as session:
            now = self._clock()
            row = self._own_thread(session, owner, thread_id, lock=True)
            for run_id in session.scalars(
                select(AnalysisRunRow.id)
                .where(AnalysisRunRow.thread_id == thread_id)
                .with_for_update()
            ).all():
                # A request that already left has no row afterward, so it counts in full now.
                session.execute(
                    update(AnalysisTurnRow)
                    .where(
                        AnalysisTurnRow.run_id == run_id,
                        AnalysisTurnRow.state == TurnState.SENT.value,
                    )
                    .values(state=TurnState.FAILED.value, cost=AnalysisTurnRow.worst_case)
                )
                settle(session, run_id, now)
            record_audit(session, now, actor, "analysis.thread.delete", thread_id, "deleted")
            session.delete(row)

    # Questions

    def draft(self, owner: str, thread_id: str | None, draft: Draft) -> Run:
        """Keep a preview with the exact text that a start would send."""
        with self._database.session() as session:
            # Previews that arrive together must not pass the limits together.
            _lock(session)
            now = self._clock()
            self._forget_drafts(session, owner)
            if thread_id is None:
                count = session.scalar(
                    select(func.count())
                    .select_from(AnalysisThreadRow)
                    .where(AnalysisThreadRow.owner == owner, AnalysisThreadRow.expires_at > now)
                )
                if (count or 0) >= MAX_THREADS:
                    raise AnalysisError("analysis_thread_limit", 409)
                row = AnalysisThreadRow(
                    id=str(uuid7()),
                    owner=owner,
                    created_at=now,
                    updated_at=now,
                    # Without a question that left, the thread ends with its preview.
                    expires_at=now + PREVIEW_LIFETIME,
                    aliases=_alias_list(draft.aliases),
                )
                session.add(row)
                session.flush()
                position = 1
            else:
                row = self._own_thread(session, owner, thread_id, lock=True)
                if len(row.aliases) != draft.known_aliases:
                    raise AnalysisError("analysis_thread_changed", 409)
                states = session.execute(
                    select(AnalysisRunRow.state, AnalysisRunRow.position).where(
                        AnalysisRunRow.thread_id == thread_id
                    )
                ).all()
                if any(state in ACTIVE_STATES for state, _ in states):
                    raise AnalysisError("analysis_run_active", 409)
                started = [at for state, at in states if state != RunState.DRAFT.value]
                if max(started, default=0) != draft.follows:
                    raise AnalysisError("analysis_thread_changed", 409)
                if len(started) >= MAX_THREAD_RUNS:
                    raise AnalysisError("analysis_run_limit", 409)
                position = max((at for _, at in states), default=0) + 1
                row.aliases = _alias_list(draft.aliases)
            run = AnalysisRunRow(
                id=str(uuid7()),
                thread_id=row.id,
                position=position,
                follows=draft.follows,
                state=RunState.DRAFT.value,
                actor_id=draft.actor_id,
                question=draft.question,
                asked=draft.asked,
                removed=draft.removed,
                scope=to_json(draft.scope),
                model=draft.model,
                reserved=0,
                created_at=now,
                evidence=to_json(draft.evidence),
                problems=[],
                tool_calls=0,
                repairs=0,
                attempts=0,
            )
            session.add(run)
            session.flush()
            session.add(
                AnalysisTurnRow(
                    run_id=run.id,
                    number=1,
                    state=TurnState.READY.value,
                    payload=draft.payload,
                    worst_case=draft.worst_case,
                )
            )
            session.flush()
            return _run(session, run)

    @staticmethod
    def _forget_drafts(session: Session, owner: str) -> None:
        """Keep only the latest previews of a caller, so that previews cannot fill the disk."""
        dropped = session.execute(
            select(AnalysisRunRow.id, AnalysisRunRow.thread_id)
            .join(AnalysisThreadRow, AnalysisThreadRow.id == AnalysisRunRow.thread_id)
            .where(AnalysisThreadRow.owner == owner, AnalysisRunRow.state == RunState.DRAFT.value)
            .order_by(AnalysisRunRow.created_at.desc(), AnalysisRunRow.id.desc())
            .offset(MAX_DRAFTS - 1)
        ).all()
        if not dropped:
            return
        # Every other change locks the thread before its runs.
        threads = session.scalars(
            select(AnalysisThreadRow.id)
            .where(AnalysisThreadRow.id.in_([thread_id for _, thread_id in dropped]))
            .order_by(AnalysisThreadRow.id)
            .with_for_update()
        ).all()
        session.execute(
            delete(AnalysisRunRow).where(
                AnalysisRunRow.id.in_([id for id, _ in dropped]),
                AnalysisRunRow.state == RunState.DRAFT.value,
            )
        )
        session.execute(
            delete(AnalysisThreadRow).where(
                AnalysisThreadRow.id.in_(threads),
                ~select(AnalysisRunRow.id)
                .where(AnalysisRunRow.thread_id == AnalysisThreadRow.id)
                .exists(),
            )
        )

    def start(self, owner: str, run_id: str, actor: str) -> Run:
        """Reserve the highest cost, and release the stored request. A repeat changes nothing."""
        with self._database.session() as session:
            _lock(session)
            now = self._clock()
            until = access_until(session, actor, now)
            row = self._own_run(session, owner, run_id)
            if row.state != RunState.DRAFT.value:
                return _run(session, row)
            standing = self._standing(session, now)
            settings = standing.settings
            if _time(row.created_at) + PREVIEW_LIFETIME <= now or row.model != settings.model:
                raise AnalysisError("analysis_preview_expired", 409)
            if (reason := standing.blocked) is not None:
                raise AnalysisError(reason, 409)
            active = session.execute(
                select(AnalysisThreadRow.owner, AnalysisRunRow.thread_id)
                .join(AnalysisThreadRow, AnalysisThreadRow.id == AnalysisRunRow.thread_id)
                .where(AnalysisRunRow.state.in_(ACTIVE_STATES))
            ).all()
            if any(thread_id == row.thread_id for _, thread_id in active):
                raise AnalysisError("analysis_run_active", 409)
            latest = session.scalar(
                select(func.max(AnalysisRunRow.position)).where(
                    AnalysisRunRow.thread_id == row.thread_id,
                    AnalysisRunRow.state != RunState.DRAFT.value,
                )
            )
            if (latest or 0) != row.follows:
                # Another question ran since the preview, and its text does not know the answer.
                raise AnalysisError("analysis_preview_expired", 409)
            if (
                len(active) >= MAX_ACTIVE_RUNS
                or sum(other == owner for other, _ in active) >= MAX_OWN_ACTIVE_RUNS
            ):
                raise AnalysisError("too_many_analysis_runs", 409)
            first = session.get_one(AnalysisTurnRow, (run_id, 1))
            if first.worst_case > settings.budgets.run:
                raise AnalysisError("analysis_budget_too_small", 409)
            row.state, row.actor_id = RunState.QUEUED.value, actor
            row.reserved = settings.budgets.run
            row.started_at, row.deadline_at, row.access_until = now, now + RUN_TIME, until
            session.add(
                AnalysisSpendRow(
                    run_id=run_id, started_at=now, model=row.model, reserved=row.reserved
                )
            )
            thread = session.get_one(AnalysisThreadRow, row.thread_id)
            thread.updated_at, thread.expires_at = now, now + THREAD_LIFETIME
            record_audit(session, now, actor, "analysis.run.start", run_id, row.model)
            session.flush()
            return _run(session, row)

    def cancel(self, owner: str, run_id: str, actor: str) -> Run:
        """Start nothing new. A request that already left can still cost money."""
        with self._database.session() as session:
            row = self._own_run(session, owner, run_id)
            if row.state in ACTIVE_STATES:
                now = self._clock()
                finish(row, RunState.CANCELED, None, now)
                drop_ready(session, run_id, "canceled")
                settle(session, run_id, now)
                record_audit(session, now, actor, "analysis.run.cancel", run_id, "canceled")
                session.flush()
            return _run(session, row)

    # The runner in the app process

    def claim(self) -> tuple[Thread, Run] | None:
        """Take one reply. A runner that stops gives it back when its lease ends."""
        with self._database.session() as session:
            now = self._clock()
            row = session.scalar(
                select(AnalysisRunRow)
                .where(
                    AnalysisRunRow.state == RunState.WORKING.value,
                    or_(AnalysisRunRow.leased_until.is_(None), AnalysisRunRow.leased_until < now),
                )
                .order_by(AnalysisRunRow.started_at, AnalysisRunRow.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            if row.attempts >= MAX_ATTEMPTS:
                finish(row, RunState.FAILED, "analysis_failed", now)
                settle(session, row.id, now)
                return None
            row.attempts, row.leased_until = row.attempts + 1, now + LEASE
            session.flush()
            thread = _thread(session, session.get_one(AnalysisThreadRow, row.thread_id))
            return thread, _run(session, row)

    def advance(self, run: Run, step: NextStep) -> bool:
        """Store the result of one reply, unless another runner took it or the run changed."""
        with self._database.session() as session:
            now, until = self._clock(), None
            if step.payload is not None:
                try:
                    until = access_until(session, run.actor_id, now)
                except AuthError:
                    step = replace(step, state=RunState.FAILED, code=ACCESS_CHANGED, payload=None)
            thread = session.get(AnalysisThreadRow, run.thread_id, with_for_update=True)
            if thread is None:
                return False
            row = session.get(AnalysisRunRow, run.id, with_for_update=True)
            count = session.scalar(
                select(func.count())
                .select_from(AnalysisTurnRow)
                .where(AnalysisTurnRow.run_id == run.id)
            )
            if (
                row is None
                or row.state != RunState.WORKING.value
                or row.attempts != run.attempts
                or count != len(run.turns)
            ):
                return False
            row.evidence, row.problems = to_json(step.evidence), list(step.problems)
            row.answer = to_json(step.answer) if step.answer is not None else None
            row.tool_calls, row.repairs = step.tool_calls, step.repairs
            row.attempts, row.leased_until = 0, None
            thread.aliases = _alias_list(step.aliases)
            if step.payload is None:
                finish(row, step.state, step.code, now)
                settle(session, run.id, now)
                return True
            row.state, row.access_until = RunState.QUEUED.value, until
            session.add(
                AnalysisTurnRow(
                    run_id=run.id,
                    number=len(run.turns) + 1,
                    state=TurnState.READY.value,
                    payload=step.payload,
                    worst_case=step.worst_case,
                )
            )
            return True

    def expire(self) -> int:
        """End the runs that waited too long, or whose caller's access ended by itself.

        An open request is left to its own time limit.
        """
        with self._database.session() as session:
            now = self._clock()
            rows = session.scalars(
                select(AnalysisRunRow)
                .where(
                    AnalysisRunRow.state.in_((RunState.QUEUED.value, RunState.WORKING.value)),
                    or_(AnalysisRunRow.deadline_at < now, AnalysisRunRow.access_until <= now),
                )
                .with_for_update(skip_locked=True)
            ).all()
            for row in rows:
                if row.access_until is not None and row.access_until <= now:
                    state, code = RunState.FAILED, ACCESS_CHANGED
                else:
                    state, code = RunState.INCOMPLETE, "analysis_timed_out"
                finish(row, state, code, now)
                drop_ready(session, row.id, code)
                settle(session, row.id, now)
            sweep_finalized_summaries(session, now)
            return len(rows)

    def restore(self) -> None:
        with self._database.session() as session:
            end_restored(session, self._clock())

    # Settings

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[AnalysisSettingsRow], str],
        revision: int,
    ) -> ProviderSettings:
        def change(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get(AnalysisSettingsRow, 1)
            if (row.revision if row is not None else 0) != revision:
                raise AnalysisError("revision_conflict", 409)
            if row is None:
                default = ProviderSettings()
                row = AnalysisSettingsRow(
                    id=1,
                    enabled=default.enabled,
                    model=default.model,
                    run_limit=default.budgets.run,
                    day_limit=default.budgets.day,
                    month_limit=default.budgets.month,
                    key_revision=0,
                    key_state=KeyState.MISSING.value,
                )
                session.add(row)
            result = apply(row)
            row.revision = revision + 1
            return "openrouter", result

        change_once(
            self._database, self._clock, ANALYSIS_LOCK, action, actor, request_key, request, change
        )
        return self.standing().settings

    def save_settings(
        self,
        revision: int,
        enabled: bool,
        model: str,
        budgets: Budgets,
        actor: str,
        request_key: str,
    ) -> ProviderSettings:
        def apply(row: AnalysisSettingsRow) -> str:
            row.enabled, row.model = enabled, model
            row.run_limit, row.day_limit, row.month_limit = budgets.run, budgets.day, budgets.month
            return "on" if enabled else "off"

        request: list[Any] = [revision, enabled, model, budgets.run, budgets.day, budgets.month]
        return self._change("analysis.settings", actor, request_key, request, apply, revision)

    def store_key(
        self, secret: SealedSecret | None, fingerprint: str, revision: int, actor: str, key: str
    ) -> ProviderSettings:
        """Replace the sealed key, or delete it. The request record holds only its fingerprint."""

        def apply(row: AnalysisSettingsRow) -> str:
            row.key_revision += 1
            row.secret_key_id = secret.key_id if secret is not None else None
            row.secret_ciphertext = secret.ciphertext if secret is not None else None
            state = KeyState.UNCHECKED if secret is not None else KeyState.MISSING
            row.key_state, row.key_details, row.key_checked_at = state.value, None, None
            if secret is None:
                row.enabled = False
            return "stored" if secret is not None else "deleted"

        return self._change("analysis.key", actor, key, [fingerprint, revision], apply, revision)
