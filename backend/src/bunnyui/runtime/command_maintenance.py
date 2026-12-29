"""Bounded command settlement keeps working when a collector is offline."""

from collections.abc import Callable
from time import monotonic

from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database


class CommandMaintenance:
    def __init__(self, database: Database, *, clock: Callable[[], float] = monotonic) -> None:
        self._repository = PostgresCommandRepository(database)
        self._clock, self._due = clock, 0.0

    def run_if_due(self) -> None:
        if self._clock() < self._due:
            return
        changed = self._repository.sweep(limit=100)
        self._due = self._clock() + (0.1 if changed >= 100 else 5)
