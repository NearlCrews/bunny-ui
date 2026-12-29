"""Bounded reads of notable packets, independent of persistence."""

from datetime import datetime
from typing import Protocol

from bunnyui.domain.movements import MovementPage


class MovementRepository(Protocol):
    def movements(self, after: datetime | None) -> MovementPage: ...
