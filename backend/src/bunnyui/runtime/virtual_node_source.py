"""The radio's side of its virtual nodes, inside the process that owns the radio.

Secrets are removed here, so the session service never holds them. The text of an app
message stays in this memory until the shared queue lets it leave. When this process ends,
or loses its ownership, a waiting message is gone and can never be sent later.
"""

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from bunnyui.domain.command_routing import (
    MESSAGES,
    PERSONAL_TEXTS,
    ChannelMessage,
    ClientPacket,
    CommandError,
    CommandRequest,
)
from bunnyui.domain.commands import Command, CommandState
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError
from bunnyui.domain.virtual_nodes import VirtualNodeError
from bunnyui.ports.commands import CommandWriter
from bunnyui.ports.virtual_nodes import LiveRadio, VirtualNodeRuntime
from bunnyui.runtime.virtual_node_link import (
    Hello,
    LinkError,
    LinkMessage,
    LinkWriter,
    Outcome,
    Received,
    Request,
    Sent,
    Serve,
    Snapshot,
    read_message,
)
from bunnyui_meshtastic.cached_packets import cached_packet_kind
from bunnyui_meshtastic.client_administration import StoredSettings, encode_administration
from bunnyui_meshtastic.client_messages import forwarded, sent_message
from bunnyui_meshtastic.client_requests import (
    Administration,
    Transmission,
    UnreadableRequest,
    read_request,
)
from bunnyui_meshtastic.client_snapshot import ClientSnapshot, SnapshotCapture
from bunnyui_meshtastic.command_wire import encode_command
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_direct.transport import RadioTransportError
from google.protobuf.message import DecodeError
from sqlalchemy.exc import SQLAlchemyError

RETRY_SECONDS = 1.0
OUTCOME_SECONDS = 2.0
MAX_REQUESTS = 64
# A person who waits longer has moved on, and may have sent the message in another way.
CLIENT_EXPIRY = timedelta(seconds=60)
# Time for the radio to store a change before BunnyUI reads its settings again.
APPLY_SECONDS = 2.0
# Looking for the next job holds the settings for a moment. Only real work outlasts this.
BUSY_SECONDS = 2.0
# The firmware saves an abandoned batch of edits 60 seconds after its last one.
BATCH_SECONDS = 75.0
_ENDED = frozenset({CommandState.REJECTED, CommandState.EXPIRED, CommandState.CANCELED})


class ClientQueue(Protocol):
    def submit(
        self,
        request: CommandRequest,
        actor: str,
        request_key: str,
        epoch: str,
        *,
        live_channel: str | None,
    ) -> Command: ...

    def ended(self, command_ids: frozenset[str]) -> dict[str, tuple[CommandState, str | None]]: ...


@dataclass(frozen=True)
class _Held:
    link: LinkWriter
    token: int
    text: str | None = field(repr=False)
    expires_at: datetime


class VirtualNodeSource:
    def __init__(
        self,
        path: Path | None,
        source: RuntimeSource,
        session: RadioSession,
        queue: ClientQueue,
        runtime: VirtualNodeRuntime,
        owned: Callable[[], bool],
        *,
        clock: Callable[[], datetime] = utc_now,
        settings_lock: asyncio.Lock | None = None,
    ) -> None:
        self._path, self._source, self._session = path, source, session
        self._queue, self._runtime, self._clock = queue, runtime, clock
        self._owned = owned
        self._settings_lock = settings_lock or asyncio.Lock()
        self._capture, self._stored = SnapshotCapture(), StoredSettings()
        self._snapshot: ClientSnapshot | None = None
        self._channels: dict[int, str] = {}
        self._link: LinkWriter | None = None
        self._writer: CommandWriter | None = None
        self._held: dict[str, _Held] = {}
        # Requests whose packet is being written.
        self._leaving: dict[str, _Held] = {}
        # Each request belongs to the link that delivered it. No app can learn its result
        # after that link ended, and another link counts its tokens again.
        self._requests: asyncio.Queue[tuple[LinkWriter, Request]] = asyncio.Queue(MAX_REQUESTS)
        self._suspended = False
        # An app uses this radio at present, or could at any moment.
        self.serving = False
        self._service_generation = 0
        self.wake = asyncio.Event()
        self.reread_at: float | None = None
        self._batch_until = 0.0

    @property
    def editing(self) -> bool:
        """Whether an app has begun a batch of edits. Until it ends, the radio saves nothing."""
        return time.monotonic() < self._batch_until

    def changed(self) -> None:
        """Read the settings again once the radio had time to store a change."""
        self.reread_at = time.monotonic() + APPLY_SECONDS

    # What the radio sends

    def receive(self, raw: bytes, *, completed: bool) -> None:
        """Take one message after the session has consumed and checked it."""
        if self._path is None:
            return
        try:
            message = mesh_pb2.FromRadio.FromString(raw)
        except DecodeError:
            return
        session = self._session
        if session.pending_probe:
            self._stored.add(message)
            self._capture.add(message)
        if not session.ready:
            return
        if message.WhichOneof("payload_variant") == "config_complete_id":
            if not completed:
                return
            # The session accepts only the answer to its own latest question.
            self._stored.complete()
            snapshot = self._capture.complete()
            if snapshot is not None and snapshot.own_node == session.node_id:
                self._snapshot = snapshot
                self._channels = session.channel_names()
                self._publish()
            return
        if not self.serving or self._link is None:
            return
        cached: int | None = None
        if message.HasField("packet"):
            # Telemetry that nobody can read names no kind. It is still passed on.
            with suppress(DecodeError):
                cached = cached_packet_kind(message.packet)
        body = forwarded(message)
        if body is not None:
            channel = (
                self._channels.get(message.packet.channel) if message.HasField("packet") else None
            )
            self._send(Received(body, cached, channel))

    def _publish(self) -> None:
        if self.serving and self._snapshot is not None:
            self._send(Snapshot.of(self._snapshot))

    def _send(self, message: LinkMessage) -> None:
        if self._link is not None:
            self._link.send(message)

    def _report(self, link: LinkWriter, token: int, state: str, code: str | None = None) -> None:
        if link is self._link:
            link.send(Outcome(token, state, code))

    # What the dispatcher asks and reports

    def held(self) -> frozenset[str]:
        return frozenset(self._held)

    def release(self, command: Command) -> Command | None:
        """Give the text to the one write that may use it."""
        held = self._held.pop(command.request.id, None)
        if held is None:
            return None
        self._leaving[command.request.id] = held
        return replace(command, request=command.request.with_text(held.text))

    def finished(self, command: Command, *, sent: bool) -> None:
        """Report a write. A failed write may still have reached the radio."""
        leaving = self._leaving.pop(command.request.id, None)
        if leaving is not None:
            self._report(leaving.link, leaving.token, "sent" if sent else "uncertain")
        if sent and command.dispatch is not None and command.request.operation in MESSAGES:
            own = self._session.node_id
            if own is not None:
                body = sent_message(encode_command(command), own, self._clock())
                channel = self._channels.get(command.request.channel_index)
                self._send(Sent(command.dispatch.packet_id, body, channel))

    # Requests of apps

    async def _handle(self, link: LinkWriter, request: Request) -> None:
        try:
            parsed = read_request(request.body, self._snapshot, administration=True)
            if isinstance(parsed, Transmission):
                await self._submit(link, request, parsed)
            elif isinstance(parsed, Administration):
                try:
                    async with asyncio.timeout(BUSY_SECONDS):
                        await self._settings_lock.acquire()
                except TimeoutError:
                    raise CommandError("radio_busy", 409) from None
                try:
                    await self._administer(link, request, parsed)
                finally:
                    self._settings_lock.release()
            else:
                raise CommandError("invalid_request")
        except (CommandError, VirtualNodeError, SourceError) as error:
            self._report(link, request.token, "refused", error.code)
        except UnreadableRequest:
            self._report(link, request.token, "refused", "invalid_request")
        except SQLAlchemyError:
            self._report(link, request.token, "refused", "storage_unavailable")

    def _epoch(self, link: LinkWriter) -> str:
        if link is not self._link:
            raise CommandError("client_request_unavailable", 409)
        if self._suspended or not self._owned():
            raise CommandError("storage_unavailable", 503)
        if self._writer is None or not self._session.ready or self._source.epoch is None:
            raise CommandError("radio_unavailable", 409)
        return self._source.epoch

    async def _submit(self, link: LinkWriter, request: Request, value: Transmission) -> None:
        epoch = self._epoch(link)
        hop_limit = self._session.command_hop_limit
        if hop_limit is None:
            raise CommandError("radio_unavailable", 409)
        channel = self._channels.get(value.channel)
        radio, target = await asyncio.to_thread(
            self._runtime.route,
            request.endpoint_id,
            LiveRadio(self._source.id, self._source.generation, hop_limit),
            value.operation,
            value.target,
        )
        now = self._clock()
        command = CommandRequest(
            uuid4().hex,
            value.operation,
            radio,
            target,
            now,
            now + CLIENT_EXPIRY,
            channel_index=value.channel,
            hop_limit=value.hop_limit,
            message=ChannelMessage(
                value.reply_to,
                value.text,
                tapback=value.tapback,
                # The slot can get another name while the message waits. It must not leave then.
                channel_name=channel if target.broadcast else None,
            )
            if value.operation in PERSONAL_TEXTS
            else None,
            client=ClientPacket(
                request.endpoint_id,
                value.packet_id,
                want_ack=value.want_ack,
                pki_encrypted=value.pki_encrypted,
                target_key=value.target_key,
            ),
            telemetry=value.telemetry,
        )
        self._epoch(link)
        # Hold the original first. The dispatcher refuses a stored request without it, so a
        # submission with an unknown result can never leave after this memory forgot it.
        self._held[command.id] = _Held(link, request.token, value.text, command.expires_at)
        try:
            await asyncio.to_thread(
                self._queue.submit,
                command,
                f"virtual-node:{request.endpoint_id}",
                command.id,
                epoch,
                live_channel=channel if target.broadcast else None,
            )
        except BaseException:
            self._held.pop(command.id, None)
            raise
        self.wake.set()

    async def _administer(self, link: LinkWriter, request: Request, value: Administration) -> None:
        epoch, own = self._epoch(link), self._session.node_id
        if not self.serving or own is None:
            raise CommandError("client_request_unavailable", 409)
        generation = self._service_generation
        message = self._stored.merge(value.message)
        if message is None:
            raise CommandError("settings_not_read", 409)
        payload = encode_administration(own, value.packet_id, message)
        await asyncio.to_thread(
            self._runtime.authorize_write,
            request.endpoint_id,
            value.kind,
            epoch,
            self._source.id,
            self._source.generation,
            self._source.revision,
        )
        self._epoch(link)
        if generation != self._service_generation:
            raise CommandError("client_request_unavailable", 409)
        writer = self._writer
        assert writer is not None
        try:
            await writer.write(payload)
        except BaseException:
            self._stored.written(message, known=False, reading=self._session.pending_probe)
            self._report(link, request.token, "uncertain")
            raise
        # The next save can come before the settings are read again. It must restore this value.
        self._stored.written(message, known=True, reading=self._session.pending_probe)
        self._report(link, request.token, "sent")
        kind = message.WhichOneof("payload_variant")
        if kind == "commit_edit_settings":
            self._batch_until = 0.0
        elif kind == "begin_edit_settings" or self.editing:
            self._batch_until = time.monotonic() + BATCH_SECONDS
        self.changed()

    async def _end_waiting(self) -> None:
        """Report each request that the queue ended before the radio had it."""
        now = self._clock()
        for command_id, held in tuple(self._held.items()):
            if now >= held.expires_at:
                self._forget(command_id, "expired")
        if not self._held:
            return
        try:
            ended = await asyncio.to_thread(self._queue.ended, self.held())
        except SQLAlchemyError:
            return
        for command_id, (state, reason) in ended.items():
            if state in _ENDED:
                self._forget(command_id, reason or state.value)

    def _forget(self, command_id: str, code: str) -> None:
        held = self._held.pop(command_id, None)
        if held is not None:
            self._report(held.link, held.token, "dropped", code)

    # Lifetime

    def suspend(self) -> None:
        """Keep forwarding, but accept and send nothing again for this session's lifetime."""
        self._suspended = True
        for command_id in tuple(self._held):
            self._forget(command_id, "storage_unavailable")

    async def run(self, writer: CommandWriter) -> None:
        if self._path is None or self._source.epoch is None:
            return
        self._writer = writer
        background = (
            asyncio.create_task(self._work()),
            asyncio.create_task(self._watch()),
        )
        try:
            while True:
                with suppress(OSError, LinkError):
                    await self._connect(self._path)
                await asyncio.sleep(RETRY_SECONDS)
        finally:
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)

    async def _work(self) -> None:
        while True:
            link, request = await self._requests.get()
            # The transport closes both directions on a failed write; the reader detects it.
            with suppress(RadioTransportError):
                await self._handle(link, request)

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(OUTCOME_SECONDS)
            await self._end_waiting()

    async def _connect(self, path: Path) -> None:
        reader, stream = await asyncio.open_unix_connection(str(path))
        link = LinkWriter(stream)
        writing = asyncio.create_task(link.run())
        self._link = link
        try:
            assert self._source.epoch is not None
            settings = self._source.settings
            node = int(str(getattr(settings, "expected_node_id", "!0"))[1:], 16)
            link.send(
                Hello(
                    self._source.id,
                    node,
                    self._source.generation,
                    self._source.epoch,
                    settings.network_id,
                )
            )
            while (message := await read_message(reader)) is not None:
                if isinstance(message, Serve):
                    self._serve(message.enabled)
                elif isinstance(message, Request):
                    try:
                        self._requests.put_nowait((link, message))
                    except asyncio.QueueFull:
                        self._report(link, message.token, "refused", "client_queue_full")
        finally:
            # No app can learn a later result, so nothing may leave after this.
            for command_id in tuple(self._held):
                self._forget(command_id, "radio_unavailable")
            self._link = None
            self._serve(False)
            self._leaving.clear()
            writing.cancel()
            try:
                await asyncio.gather(writing, return_exceptions=True)
                # Only one task may drain the socket, including during teardown.
                with suppress(OSError, TimeoutError):
                    async with asyncio.timeout(0.5):
                        await link.flush()
            finally:
                link.close()

    def _serve(self, enabled: bool) -> None:
        if not enabled:
            self._service_generation += 1
            while not self._requests.empty():
                link, request = self._requests.get_nowait()
                self._report(link, request.token, "refused", "client_request_unavailable")
        if enabled == self.serving:
            return
        self.serving = enabled
        self._publish()
