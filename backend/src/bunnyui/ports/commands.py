"""Every command caller shares these queue and route contracts."""

from datetime import datetime
from typing import Protocol

from bunnyui.domain.command_routing import CommandRadio, CommandRequest
from bunnyui.domain.command_views import (
    CommandControl,
    CommandPage,
    NodeCommandCapabilities,
    PreparedCommandRoute,
)
from bunnyui.domain.commands import Command, CommandEvidence


class CommandRepository(Protocol):
    def by_request(self, actor: str, request_key: str) -> Command | None: ...

    def control(self) -> CommandControl: ...

    def set_paused(
        self, paused: bool, revision: int, actor: str, request_key: str, epoch: str
    ) -> CommandControl: ...

    def submit(
        self, request: CommandRequest, actor: str, request_key: str, epoch: str
    ) -> Command: ...

    def get(self, command_id: str) -> Command: ...

    def page(
        self,
        source_id: str | None = None,
        after: str | None = None,
        limit: int = 50,
        node_id: str | None = None,
    ) -> CommandPage: ...

    def cancel(
        self, command_id: str, actor: str, request_key: str, *, own_message: bool = False
    ) -> Command: ...


class CommandRoutes(Protocol):
    def capabilities(self, node_id: str) -> NodeCommandCapabilities: ...

    def prepare(self, node_id: str, source_id: str, channel_index: int) -> PreparedCommandRoute: ...


class CommandWriter(Protocol):
    async def write(self, payload: bytes) -> None: ...


class CommandExecution(Protocol):
    """What only the source process that owns the physical radio may call."""

    def claim_next(
        self,
        radio: CommandRadio,
        epoch: str,
        *,
        channels: frozenset[int],
        mqtt_channels: frozenset[int],
        held: frozenset[str] = frozenset(),
    ) -> Command | None:
        """Commit one due command. `channels` are enabled, and `mqtt_channels` work right now.

        `held` names the app messages whose text the caller has in memory.
        """
        ...

    def settle_lost(
        self, radio: CommandRadio, epoch: str, *, cutoff: datetime, active: frozenset[int]
    ) -> int:
        """End response periods up to `cutoff`, and every dispatch whose packet is not `active`.

        Take `cutoff` before recording the evidence that was already received.
        """
        ...

    def end_session(self, radio: CommandRadio, epoch: str) -> int: ...

    def add_evidence(self, command_id: str, evidence: CommandEvidence, epoch: str) -> Command: ...

    def fail_dispatch(self, command_id: str, radio: CommandRadio, epoch: str) -> Command: ...
