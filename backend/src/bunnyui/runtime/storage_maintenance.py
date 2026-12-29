"""Give storage maintenance a bounded share of the projector's time.

The worker projects new work and maintains storage in one thread, on the one connection that
owns the projector role. Maintenance therefore never competes with a projection, and it ends
with the lock. Each call takes at most one step, so new work never waits longer than that.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path
from time import monotonic

from bunnyui.domain.observations import utc_now
from bunnyui.runtime.maintenance import Maintenance, MaintenanceRules
from bunnyui.storage.database import RETRYABLE_STATES, sqlstate
from bunnyui.storage.evidence_rebuild import evidence_ready
from bunnyui.storage.ingestion import apply_metadata
from bunnyui.storage.projector import (
    MAX_QUEUED_TRANSITIONS,
    Projector,
    queue_storage_transitions,
)
from bunnyui.storage.retention import activate_guarantees
from bunnyui.storage.sources import release_request
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

RULES = MaintenanceRules(apply_metadata=apply_metadata, release_request=release_request)
# With a backlog, projection gets at least this many times the duration of the last step.
PROJECTION_SHARE = 4.0


class StorageMaintenance:
    """Schedule steps for as long as the worker runs, whichever projector owns the role.

    The clock check and the due times survive a lost connection. Starting them again would
    trust a clock that had just stepped, and make every task due at once.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        free_space_path: Path | None = None,
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._clock, self._wall_clock = clock, wall_clock
        self._maintenance = Maintenance(
            self._transaction, engine, RULES, free_space_path=free_space_path, clock=clock
        )
        self._projector: Projector | None = None
        self._prepared = False
        self._unannounced = True
        self._progressed = True
        self._resume_at = clock()

    def run(self, projector: Projector, *, busy: bool) -> bool:
        """Take at most one step, and report whether another one can follow at once.

        A backlog limits maintenance to its share of the time. So does a step that achieved
        nothing, because a statement that always times out could otherwise use all of it.
        """
        if projector is not self._projector:
            self._projector, self._prepared, self._unannounced = projector, False, True
        started = self._clock()
        if started < self._resume_at and (busy or not self._progressed):
            return False
        self._progressed = projector.maintain_once(self._step)
        finished = self._clock()
        self._resume_at = finished + PROJECTION_SHARE * (finished - started)
        return self._progressed

    def _transaction(self) -> AbstractContextManager[Session]:
        if self._projector is None:
            raise RuntimeError("storage maintenance has no projector")
        return self._projector.transaction()

    def _step(self) -> bool:
        try:
            if not self._prepared and not self._prepare():
                return False
            if self._unannounced:
                self._announce()
            step = self._maintenance.run_step(self._wall_clock())
            if step.transition is not None:
                self._announce()
            return step.task is not None
        except DBAPIError as error:
            if error.connection_invalidated or sqlstate(error) not in RETRYABLE_STATES:
                raise
            # The interrupted step can have recorded a change of stage before it failed.
            self._unannounced = True
            return False

    def _prepare(self) -> bool:
        """Record what this release guarantees, once its evidence is complete.

        The projector refuses records from before the late floor, and admission compares a
        retry with a compacted receipt. No floor moves before both are recorded.
        """
        with self._transaction() as session:
            if not evidence_ready(session):
                return False
            activate_guarantees(session, late_fence=True, digest_retry=True)
        self._prepared = True
        return True

    def _announce(self) -> None:
        """Queue the event of each recorded change of stage, including one from before a crash."""
        with self._transaction() as session:
            queued = queue_storage_transitions(session)
        self._unannounced = queued == MAX_QUEUED_TRANSITIONS
