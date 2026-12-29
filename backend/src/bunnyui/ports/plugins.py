"""Public adapter and configured-collector contracts. No database handles."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

from bunnyui.domain.observations import WorkReceipt
from bunnyui.domain.plugins import PluginManifest
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.ports.observations import ObservationWorkPort
from bunnyui.ports.secrets import SecretOpener


class ObservationAdapter(Protocol):
    @property
    def manifest(self) -> PluginManifest: ...

    def start(self, sink: ObservationWorkPort) -> None: ...

    def collect(self) -> WorkReceipt: ...

    def stop(self) -> None: ...


class ConfiguredSourceCollector(Protocol):
    """Runtime collector session executed by the connector supervisor."""

    @property
    def transport_state(self) -> str: ...

    @property
    def serves_apps(self) -> bool:
        """Whether connected apps depend on this session during a database outage."""
        ...

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None: ...


SourceConnectionValidator = Callable[
    [RuntimeSource, SecretOpener, asyncio.Event], Awaitable[str | None]
]
