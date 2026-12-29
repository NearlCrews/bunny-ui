"""Continue the runs beside the API: calculate what a model asked for, and check its answers.

This thread belongs to the app process, because that process may read the mesh. It has no key
and no connection to a model host. No request of a person waits for it.
"""

from collections.abc import Callable
from threading import Event, Thread
from time import monotonic

from bunnyui.runtime.background import repeat
from bunnyui.services.analysis_runs import QuestionService

POLL_SECONDS = 0.5
EXPIRY_SECONDS = 5.0


class AnalysisWorker:
    def __init__(self, questions: QuestionService, clock: Callable[[], float] = monotonic) -> None:
        self._questions, self._clock = questions, clock
        self._thread: Thread | None = None
        self._expiry_due = clock()

    def start(self, stop: Event) -> None:
        self._thread = Thread(target=self._run, args=(stop,), name="bunny-ui-analysis", daemon=True)
        self._thread.start()

    def join(self, timeout: float = 2.0) -> None:
        """Wait a moment for the present step. The lease gives a lost one to the next process."""
        if self._thread is not None:
            self._thread.join(timeout)

    def run_once(self) -> bool:
        if self._clock() >= self._expiry_due:
            self._questions.expire()
            self._expiry_due = self._clock() + EXPIRY_SECONDS
        return self._questions.work()

    def _run(self, stop: Event) -> None:
        # A lost step keeps its lease, which gives it to a later attempt.
        repeat(stop, self.run_once, POLL_SECONDS, "analysis_step_failed")
