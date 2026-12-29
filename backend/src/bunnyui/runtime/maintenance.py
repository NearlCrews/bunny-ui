"""Schedule summaries, retention, and storage checks in small fair steps.

One call to `run_step` does at most one unit of work: one bucket, one batch, or one phase of
one partition. The worker calls it between projection batches, so neither can starve the
other. The caller supplies transactions on the connection that owns the projector role.
Only a concurrent detach opens its own connection, because PostgreSQL refuses to run one
inside a transaction.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

from bunnyui.domain.observations import utc_now
from bunnyui.domain.rollups import BlockedReason, MaintenanceBlocked
from bunnyui.storage.database import RETRYABLE_STATES, sqlstate
from bunnyui.storage.disk_usage import StorageTransition, probe_storage, record_probe
from bunnyui.storage.metadata_baseline import MetadataRule, fold_metadata
from bunnyui.storage.retention import (
    PruneCategory,
    RequestRelease,
    Transaction,
    advance_floors,
    next_fold_limit,
    prune,
    retire_next,
)
from bunnyui.storage.retention_tables import MaintenanceTaskRow
from bunnyui.storage.rollups import finalize_next, recompute_next, seed_buckets
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

CLOCK_TOLERANCE = timedelta(minutes=5)
CLOCK_SUSPENSION_SECONDS = 3600.0
# A task's stored progress time is refreshed at most this often.
PROGRESS_SECONDS = 60.0
DATABASE_BUSY = "database_busy"


@dataclass(frozen=True)
class MaintenanceRules:
    """Rules that other modules own, so that maintenance never follows a second copy."""

    apply_metadata: MetadataRule
    release_request: RequestRelease


@dataclass(frozen=True)
class MaintenanceStep:
    """What one call did. An idle step has no task."""

    task: str | None = None
    # The caller publishes a change of storage stage as an event.
    transition: StorageTransition | None = None


@dataclass(frozen=True)
class _Outcome:
    progressed: bool
    transition: StorageTransition | None = None
    # Why a task that could not finish will try again.
    retry: str | None = None


@dataclass
class _Task:
    name: str
    run: Callable[[datetime], _Outcome]
    idle_seconds: float
    # This task deletes or finalizes something according to its age.
    trusts_clock: bool = True
    due: float = 0.0
    blocked: str | None = None
    reported: bool = False
    progress_due: float = field(default=0.0)


class ClockGuard:
    """Suspend age-based work when the wall clock and elapsed time disagree.

    A forward step could otherwise finalize or retire valid recent days. This cannot detect
    a clock that was already wrong when the process started.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._base: tuple[datetime, float] | None = None
        self._suspended_until = 0.0

    def trusts(self, now: datetime) -> bool:
        elapsed = self._clock()
        if self._base is not None:
            wall, start = self._base
            drift = (now - wall) - timedelta(seconds=elapsed - start)
            if abs(drift) > CLOCK_TOLERANCE:
                self._suspended_until = elapsed + CLOCK_SUSPENSION_SECONDS
        # Comparing neighboring calls also accepts a slow correction by the time service.
        self._base = (now, elapsed)
        return elapsed >= self._suspended_until


class Maintenance:
    def __init__(
        self,
        transaction: Transaction,
        engine: Engine,
        rules: MaintenanceRules,
        *,
        free_space_path: Path | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._transaction = transaction
        self._engine = engine
        self._rules = rules
        self._path = free_space_path
        self._clock = clock
        self._guard = ClockGuard(clock)
        self._next = 0
        start = clock()
        self._tasks = [
            _Task("storage", self._measure, 60.0, trusts_clock=False),
            _Task("floors", self._advance, 60.0),
            _Task("seed", self._seed, 300.0),
            _Task("recompute", self._recompute, 5.0, trusts_clock=False),
            _Task("finalize", self._finalize, 60.0),
            _Task("metadata", self._fold, 300.0),
            *(
                _Task(f"prune_{category.value}", self._pruner(category), 300.0)
                for category in PruneCategory
            ),
            _Task("retire", self._retire, 30.0),
        ]
        for task in self._tasks:
            task.due = task.progress_due = start

    def run_step(self, now: datetime | None = None) -> MaintenanceStep:
        """Run the next due task that has work, and return after its first unit."""
        at = now if now is not None else utc_now()
        trusted = self._guard.trusts(at)
        for _ in self._tasks:
            task = self._tasks[self._next]
            self._next = (self._next + 1) % len(self._tasks)
            if self._clock() < task.due:
                continue
            outcome = self._attempt(task, at, trusted)
            if not outcome.progressed:
                task.due = self._clock() + task.idle_seconds
            if outcome.progressed or outcome.transition is not None:
                return MaintenanceStep(task.name, outcome.transition)
        return MaintenanceStep()

    def _attempt(self, task: _Task, now: datetime, trusted: bool) -> _Outcome:
        try:
            if task.trusts_clock and not trusted:
                raise MaintenanceBlocked(BlockedReason.CLOCK_DISAGREEMENT)
            outcome = task.run(now)
        except MaintenanceBlocked as error:
            outcome = _Outcome(False, retry=error.reason.value)
        except DBAPIError as error:
            if error.connection_invalidated or sqlstate(error) not in RETRYABLE_STATES:
                raise
            outcome = _Outcome(False, retry=DATABASE_BUSY)
        self._report(task, now, outcome)
        return outcome

    def _report(self, task: _Task, now: datetime, outcome: _Outcome) -> None:
        """Store a change of state, but not the result of every idle attempt."""
        changed = not task.reported or outcome.retry != task.blocked
        progress = outcome.progressed and self._clock() >= task.progress_due
        if not changed and not progress:
            return
        with self._transaction() as session:
            row = session.get(MaintenanceTaskRow, task.name)
            if row is None:
                row = MaintenanceTaskRow(name=task.name)
                session.add(row)
            if row.blocked_reason != outcome.retry:
                row.blocked_reason = outcome.retry
                row.blocked_since = now if outcome.retry is not None else None
            if outcome.progressed:
                row.progressed_at = now
        task.reported, task.blocked = True, outcome.retry
        if outcome.progressed:
            task.progress_due = self._clock() + PROGRESS_SECONDS

    def _measure(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            transition = record_probe(session, probe_storage(session, self._path, now))
        return _Outcome(False, transition)

    def _advance(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            advance_floors(session, now)
        return _Outcome(False)

    def _seed(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            return _Outcome(seed_buckets(session, now) > 0)

    def _recompute(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            return _Outcome(recompute_next(session, now) is not None)

    def _finalize(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            return _Outcome(finalize_next(session, now) is not None)

    def _fold(self, now: datetime) -> _Outcome:
        with self._transaction() as session:
            until = next_fold_limit(session, now)
            if until is None:
                return _Outcome(False)
            return _Outcome(fold_metadata(session, until, self._rules.apply_metadata) > 0)

    def _pruner(self, category: PruneCategory) -> Callable[[datetime], _Outcome]:
        def run(now: datetime) -> _Outcome:
            with self._transaction() as session:
                result = prune(session, category, now, self._rules.release_request)
            return _Outcome(result.removed > 0)

        return run

    def _retire(self, now: datetime) -> _Outcome:
        step = retire_next(self._transaction, self._engine, now)
        if step is None:
            return _Outcome(False)
        return _Outcome(step.retry is None, retry=step.retry)
