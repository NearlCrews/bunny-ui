"""Prepare conversation summaries beside the API and check their replies."""

from collections.abc import Callable
from datetime import datetime
from threading import Event, Thread

from bunnyui.domain.observations import utc_now
from bunnyui.domain.summaries import CONVERSATION_SUMMARIES
from bunnyui.runtime.background import repeat
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.summaries import PostgresSummaries
from bunnyui.storage.summary_conversations import read_conversations

POLL_SECONDS = 1.0


class SummaryWorker:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database = database
        self._clock = clock
        self._summaries = PostgresSummaries(database, clock)
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        self._thread = Thread(
            target=repeat,
            args=(stop, self.run_once, POLL_SECONDS, "summary_step_failed"),
            name="bunny-ui-summary-worker",
            daemon=True,
        )
        self._thread.start()

    def join(self, timeout: float = 2.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def run_once(self) -> bool:
        if not self._database.schema_ready():
            return False
        with self._database.session() as session:
            if not session.get_one(RuntimeState, 1).fixture_mode:
                return False
        self._summaries.expire_interrupted_work()
        if self._summaries.finish_next_conversation():
            return True
        work = self._summaries.claim_due(CONVERSATION_SUMMARIES)
        if work is None:
            return False
        self._summaries.prepare(work, read_conversations(self._database, work, self._clock()))
        return True
