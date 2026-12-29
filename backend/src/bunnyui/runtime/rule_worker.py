"""Give the rule engine its turns between projection batches.

The engine shares the projector's thread and connection. Exactly one engine therefore runs,
and a worker that lost the projector lock cannot commit a rule run.
"""

from collections.abc import Callable
from datetime import datetime
from time import monotonic

from bunnyui.domain.observations import utc_now
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.storage.database import RETRYABLE_STATES, sqlstate
from bunnyui.storage.projector import Projector, ProjectorLostLock
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rule_maintenance import BATCH, sweep_rules
from sqlalchemy.exc import DBAPIError

STEP_SECONDS = 1.0
FAILURE_SECONDS = 30.0
SWEEP_SECONDS = 60.0


class RuleWorker:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._engine = RuleEngine(Re2Patterns().matches, wall_clock)
        self._clock, self._wall_clock = clock, wall_clock
        self._step_at = self._sweep_at = clock()

    def run_if_due(self, projector: Projector) -> None:
        """Take one engine step a second, or at once while more input waits."""
        now = self._clock()
        if now >= self._step_at:
            delay = projector.maintain_once(lambda: self._step(projector))
            self._step_at = self._clock() + delay
        if now >= self._sweep_at:
            full = projector.maintain_once(lambda: self._sweep(projector))
            self._sweep_at = self._clock() + (STEP_SECONDS if full else SWEEP_SECONDS)

    def _step(self, projector: Projector) -> float:
        """Take one step, and return the seconds until the next one."""
        try:
            with projector.transaction() as session:
                return 0 if self._engine.step(session) else STEP_SECONDS
        except DBAPIError as error:
            require_retryable(error)
            return STEP_SECONDS
        except ProjectorLostLock:
            raise
        except Exception:
            # Rules must never stop the collection of data. The attention list reports an
            # engine that finished no step for some time.
            return FAILURE_SECONDS

    def _sweep(self, projector: Projector) -> bool:
        try:
            with projector.transaction() as session:
                return sweep_rules(session, self._wall_clock()) >= BATCH
        except DBAPIError as error:
            require_retryable(error)
            return False


def require_retryable(error: DBAPIError) -> None:
    """Leave the work for the next turn when another transaction holds a lock."""
    if error.connection_invalidated or sqlstate(error) not in RETRYABLE_STATES:
        raise error
