"""One source owns both receive processing and its connection's paced command writer."""

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any, Protocol

from bunnyui.domain.command_routing import CommandError, CommandRadio, CommandRequest
from bunnyui.domain.commands import Command, CommandEvidence, EvidenceKind
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import MeshObservation
from bunnyui.domain.observations import Protocol as MeshProtocol
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.ports.commands import CommandExecution, CommandWriter
from bunnyui.runtime.command_evidence import received_evidence
from bunnyui_meshtastic.command_wire import encode_command
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_direct.transport import RadioTransportError
from sqlalchemy.exc import DataError, SQLAlchemyError

MAX_ACTIVE = 100
MAX_EVIDENCE = 64
# No new database call of the final drain starts after this. The supervisor ends a source
# process 12 seconds after it asks the process to stop.
FINAL_DRAIN_SECONDS = 3.0


async def uninterrupted(work: Coroutine[Any, Any, None]) -> None:
    """Finish bounded cleanup, and only then pass on another cancellation."""
    task = asyncio.create_task(work)
    canceled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as error:
            canceled = error
    task.result()
    if canceled is not None:
        raise canceled


class AppMessages(Protocol):
    """The requests of connected apps, whose content only this process has."""

    # Set when a new request waits, so that it does not wait for the next poll.
    wake: asyncio.Event

    def held(self) -> frozenset[str]: ...

    def release(self, command: Command) -> Command | None: ...

    def finished(self, command: Command, *, sent: bool) -> None: ...


class CommandDispatcher:
    def __init__(
        self,
        repository: CommandExecution,
        source: RuntimeSource,
        session: RadioSession,
        owned: Callable[[], bool],
        *,
        poll_seconds: float = 2,
        clock: Callable[[], datetime] = utc_now,
        settings_lock: asyncio.Lock | None = None,
        mqtt_connected: Callable[[], bool] = lambda: False,
        apps: AppMessages | None = None,
    ) -> None:
        self._repository, self._source, self._session = repository, source, session
        self._settings_lock = settings_lock or asyncio.Lock()
        self._owned, self._poll_seconds, self._clock = owned, poll_seconds, clock
        self._mqtt_connected, self._apps = mqtt_connected, apps
        # The radio of the latest claim or settlement. Its dispatches still need an end when
        # the session can no longer send.
        self._held: CommandRadio | None = None
        # Every dispatch whose write began, by packet ID, until its end is stored.
        self._active: dict[int, Command] = {}
        self._evidence: deque[CommandEvidence] = deque()
        # Active packets with an interrupted write or with lost evidence.
        self._uncertain: set[int] = set()
        self._database_call: asyncio.Task[object] | None = None
        self.evidence_dropped = 0

    def _radio(self) -> CommandRadio | None:
        settings, session = self._source.settings, self._session
        if (
            not isinstance(settings, DirectSettings)
            or not self._source.epoch
            or not self._owned()
            or not session.ready
            or session.pending_probe
            or session.command_tx_enabled is not True
            or session.command_hop_limit is None
            or not session.command_channels
        ):
            return None
        return CommandRadio(
            self._source.id,
            settings.network_id,
            MeshProtocol.MESHTASTIC,
            settings.expected_node_id,
            self._source.generation,
            session.command_hop_limit,
            # The operator's choice. The present state of the MQTT path is a separate fact.
            selected_for_mqtt=settings.mqtt_command_radio,
        )

    def _mqtt_channels(self) -> frozenset[int]:
        """Return the channels whose MQTT path works at this moment."""
        channels, _reason = self._session.mqtt_command_readiness(
            proxy_connected=self._mqtt_connected()
        )
        return frozenset(channels)

    def _path_ready(self, request: CommandRequest) -> bool:
        if request.channel_index not in self._session.command_channels:
            return False
        if (
            request.message is not None
            and request.message.channel_name is not None
            and self._session.channel_names().get(request.channel_index)
            != request.message.channel_name
        ):
            return False
        return not request.target.mqtt_only or request.channel_index in self._mqtt_channels()

    def _receiver(self) -> CommandRadio | None:
        """Return the radio whose dispatches can still receive evidence.

        A probe or a changed setting stops new sends, but not the answers to earlier ones.
        Lost ownership or a failed session stops both.
        """
        if not self._active or not self._owned() or not self._session.ready:
            return None
        return self._held

    def broker_ack(self, packet_id: int, origin: int, destination: int) -> None:
        radio = self._receiver()
        if radio is None or packet_id not in self._active:
            return
        self._offer(
            CommandEvidence(
                EvidenceKind.BROKER_ACK,
                radio.source_id,
                radio.generation,
                radio.network_id,
                packet_id,
                f"!{origin:08x}",
                f"!{destination:08x}",
                self._clock(),
                "live",
                authenticity="broker_reported",
            )
        )

    def observe(self, raw: bytes, observations: tuple[MeshObservation, ...], at: datetime) -> None:
        radio = self._receiver()
        if radio is None:
            return
        evidence = received_evidence(
            raw, observations, at, radio=radio, session=self._session, active=self._active
        )
        if evidence is not None:
            self._offer(evidence)

    def _offer(self, evidence: CommandEvidence) -> None:
        if len(self._evidence) < MAX_EVIDENCE:
            self._evidence.append(evidence)
            return
        self.evidence_dropped += 1
        self._uncertain.add(evidence.request_packet_id)

    async def _call[**P, T](self, call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run one database call, and keep it visible to shutdown when this await is canceled.

        A canceled await does not stop a database thread. Nothing may settle the session
        until that thread has finished.
        """
        task = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
        self._database_call = task
        await asyncio.wait((task,))
        self._database_call = None
        return task.result()

    async def _record(self, radio: CommandRadio, epoch: str, *, until: float | None = None) -> None:
        """Record the evidence that was queued when this pass began, oldest first.

        An item leaves the queue only when its result is known. The repository ignores a
        repeated item, so a retry after a lost database result changes nothing twice.
        """
        for _ in range(len(self._evidence)):
            if until is not None and asyncio.get_running_loop().time() >= until:
                return
            evidence = self._evidence[0]
            packet_id = evidence.request_packet_id
            command = self._active.get(packet_id)
            if command is not None:
                try:
                    updated = await self._call(
                        self._repository.add_evidence, command.request.id, evidence, epoch
                    )
                except CommandError, DataError:
                    # A retry cannot succeed, and it would hold back all later evidence.
                    self._evidence.popleft()
                    self._uncertain.add(packet_id)
                    raise
                if updated.terminal:
                    self._active.pop(packet_id, None)
            self._evidence.popleft()
        # Recorded evidence can already have ended one of these, so they come last.
        for packet_id in tuple(self._uncertain):
            if until is not None and asyncio.get_running_loop().time() >= until:
                return
            command = self._active.get(packet_id)
            if command is not None:
                await self._call(self._repository.fail_dispatch, command.request.id, radio, epoch)
                self._active.pop(packet_id, None)
            self._uncertain.discard(packet_id)

    async def _settle(self, radio: CommandRadio, epoch: str) -> None:
        """End response periods, but only up to a time whose evidence is all recorded."""
        # Take the time before the drain, and never advance it. A reply that arrives while the
        # database is busy then keeps its response period open until the next pass.
        cutoff = self._clock()
        await self._record(radio, epoch)
        await self._call(
            self._repository.settle_lost,
            radio,
            epoch,
            cutoff=cutoff,
            active=frozenset(self._active),
        )
        self._active = {
            packet_id: command
            for packet_id, command in self._active.items()
            if command.dispatch is not None
            and command.dispatch.at + command.request.response_timeout > cutoff
        }

    async def _send_next(self, writer: CommandWriter, stop: asyncio.Event, epoch: str) -> None:
        # Read the session again after the settlement. A probe clears its channels, and these
        # must not look disabled. No await separates this check from the values that it covers.
        radio = self._radio()
        if radio is None or stop.is_set() or len(self._active) >= MAX_ACTIVE:
            return
        self._held = radio
        # If this raises after its commit, the next settlement finds a dispatch that is not
        # active, and ends it as unknown.
        command = await self._call(
            self._repository.claim_next,
            radio,
            epoch,
            channels=frozenset(self._session.command_channels),
            mqtt_channels=self._mqtt_channels(),
            held=self._apps.held() if self._apps is not None else frozenset(),
        )
        if command is None or command.dispatch is None:
            return
        ready = command
        if command.request.client is not None:
            # The app can lose its connection during the database await, and its request then
            # leaves this memory.
            ready = self._apps.release(command) if self._apps is not None else None
        # The claim can return after expiry or after the radio's readiness changed.
        if (
            ready is None
            or stop.is_set()
            or self._clock() >= command.request.expires_at
            or self._radio() != radio
            or not self._path_ready(command.request)
        ):
            if ready is not None:
                self._report(ready, sent=False)
            await self._call(self._repository.fail_dispatch, command.request.id, radio, epoch)
            return
        packet_id = command.dispatch.packet_id
        self._active[packet_id] = command
        try:
            await writer.write(encode_command(ready))
        except BaseException:
            # The radio may have sent it, and may even have answered already.
            self._uncertain.add(packet_id)
            self._report(ready, sent=False)
            raise
        self._report(ready, sent=True)

    def _report(self, command: Command, *, sent: bool) -> None:
        if self._apps is not None:
            self._apps.finished(command, sent=sent)

    async def _pause(self, stop: asyncio.Event) -> None:
        """Wait for the next poll, a stop, or a new request of an app."""
        events = [stop] if self._apps is None else [stop, self._apps.wake]
        waiting = [asyncio.create_task(event.wait()) for event in events]
        try:
            await asyncio.wait(
                waiting, timeout=self._poll_seconds, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)
        if self._apps is not None:
            self._apps.wake.clear()

    async def _finish(self, epoch: str) -> None:
        """Record what this session received, and then settle everything that it still owns."""
        if self._database_call is not None:
            with contextlib.suppress(SQLAlchemyError, CommandError):
                await self._database_call
            self._database_call = None
        radio = self._held
        if radio is None:
            return
        until = asyncio.get_running_loop().time() + FINAL_DRAIN_SECONDS
        with contextlib.suppress(SQLAlchemyError, CommandError):
            await self._record(radio, epoch, until=until)
        with contextlib.suppress(SQLAlchemyError, CommandError):
            await self._call(self._repository.end_session, radio, epoch)

    async def run(self, writer: CommandWriter, stop: asyncio.Event) -> None:
        epoch = self._source.epoch
        if epoch is None:
            return
        try:
            while not stop.is_set() and self._owned():
                self._held = self._radio() or self._held
                # A frame that is received during a probe can reach `observe` later than its
                # receive time, so response periods stay open until the bounded probe ends.
                if self._held is not None and not self._session.pending_probe:
                    # Collection continues; no bytes are written after an uncertain DB result.
                    with contextlib.suppress(SQLAlchemyError, CommandError):
                        await self._settle(self._held, epoch)
                        if not self._settings_lock.locked():
                            async with self._settings_lock:
                                await self._send_next(writer, stop, epoch)
                await self._pause(stop)
        except RadioTransportError:
            # The transport closes both directions on a failed write; the reader detects it.
            pass
        finally:
            await uninterrupted(self._finish(epoch))
