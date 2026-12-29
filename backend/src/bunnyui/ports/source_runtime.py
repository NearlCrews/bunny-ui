"""Public collector status and loss submission boundary."""

from typing import Any, Protocol

from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth


class SourceStatusSink(Protocol):
    def health(self, source: RuntimeSource, health: SourceHealth) -> bool: ...
    def submit_gap(self, payload: dict[str, Any]) -> bool: ...
