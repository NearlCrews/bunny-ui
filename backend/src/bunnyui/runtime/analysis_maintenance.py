"""Remove expired question threads and access log entries between projection batches."""

from collections.abc import Callable
from datetime import datetime
from time import monotonic

from bunnyui.domain.observations import utc_now
from bunnyui.runtime.rule_worker import STEP_SECONDS, SWEEP_SECONDS, require_retryable
from bunnyui.storage.analysis_maintenance import BATCH, sweep_analysis
from bunnyui.storage.projector import Projector
from sqlalchemy.exc import DBAPIError


class AnalysisMaintenance:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._clock, self._wall_clock = clock, wall_clock
        self._due = clock()

    def run_if_due(self, projector: Projector) -> None:
        """Sweep once a minute, or each second while a full batch leaves more to do."""
        if self._clock() < self._due:
            return
        full = projector.maintain_once(lambda: self._sweep(projector))
        self._due = self._clock() + (STEP_SECONDS if full else SWEEP_SECONDS)

    def _sweep(self, projector: Projector) -> bool:
        try:
            with projector.transaction() as session:
                return sweep_analysis(session, self._wall_clock()) >= BATCH
        except DBAPIError as error:
            require_retryable(error)
            return False
