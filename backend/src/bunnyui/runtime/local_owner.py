"""Drive typed owner-name operations from the direct collector's existing read loop."""

import asyncio
import hmac
import secrets
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress

from bunnyui.domain.owner_management import OwnerEnd, OwnerJob, OwnerProfile, OwnerStage
from bunnyui.ports.commands import CommandWriter
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui_meshtastic.command_wire import MAX_COMMAND_FRAME
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from google.protobuf.message import DecodeError
from sqlalchemy.exc import SQLAlchemyError


class LocalOwnerDriver:
    def __init__(
        self,
        repository: PostgresOwnerManagement,
        generation: int,
        epoch: str,
        lock: asyncio.Lock,
        binding: Callable[[], OwnerProfile | None],
        local_public_key: Callable[[], bytes | None],
        *,
        waiting: Callable[[], bool],
        changed: Callable[[], None],
    ) -> None:
        self._repo, self._generation, self._epoch = repository, generation, epoch
        self._lock, self._binding = lock, binding
        self._local_public_key = local_public_key
        self._waiting, self._changed = waiting, changed
        self._key = b""
        self._next_poll = self._deadline = 0.0
        self._profile: OwnerProfile | None = None
        self._job: OwnerJob | None = None
        self._exchange: LocalOwnerExchange | None = None
        self._mutated = False
        self._locked = False
        self._sent: deque[tuple[int, int]] = deque(maxlen=128)

    def new_connection(self) -> None:
        # A read from an earlier connection cannot authorize a change after a reconnect.
        self._key = secrets.token_bytes(32)
        self._sent.clear()

    @property
    def active(self) -> bool:
        return self._exchange is not None

    async def poll(self, writer: CommandWriter) -> None:
        now = time.monotonic()
        if self.active:
            if now >= self._deadline or self._profile != self._binding():
                await self.close()
            return
        # A change inside an app's batch would look saved before the radio stored it.
        if now < self._next_poll or self._lock.locked() or self._waiting():
            return
        self._next_poll = now + 1
        profile = self._binding()
        if profile is None:
            return
        await self._lock.acquire()
        self._locked = True
        try:
            job = await asyncio.to_thread(self._repo.claim, profile, self._generation, self._epoch)
            if job is None:
                return
            self._job, self._profile = job, profile
            # A new enrollment needs a fresh read even on the same radio and connection.
            binding = f"{profile.native_id}:{job.enrollment_revision}"
            key = hmac.digest(self._key, binding.encode(), "sha256")
            self._exchange = LocalOwnerExchange(
                int(profile.native_id[1:], 16),
                job.action,
                revision_key=key,
                local_public_key=self._local_public_key(),
                expected_revision=job.expected_revision,
                long_name=job.long_name,
            )
            self._deadline = now + 30
            await self._send(writer, self._exchange.start(), "reading")
        except ValueError, SQLAlchemyError:
            # A lost claim or stage update can never authorize a radio write.
            await self.close()
        finally:
            if self._job is None and self._locked:
                self._unlock()

    async def _send(self, writer: CommandWriter, body: bytes, stage: OwnerStage) -> None:
        assert self._profile is not None and self._job is not None
        allowed = await asyncio.to_thread(
            self._repo.advance, self._job.id, self._profile, self._generation, self._epoch, stage
        )
        if not allowed or self._profile != self._binding() or time.monotonic() >= self._deadline:
            await self.close()
            return
        if stage == "writing":
            self._mutated = True
        assert self._exchange is not None
        self._sent.append((int(self._profile.native_id[1:], 16), self._exchange.pending_id))
        await writer.write(body)
        if stage == "writing":
            self._changed()

    async def receive(self, writer: CommandWriter, raw: bytes) -> bool:
        """Keep owner replies, including late local replies, out of observation and phone feeds."""
        if not self._sent or len(raw) > MAX_COMMAND_FRAME:
            return False
        try:
            frame = mesh_pb2.FromRadio.FromString(raw)
            packet = frame.packet
            native = getattr(packet, "from")
            if (
                packet.to != native
                or packet.via_mqtt
                or packet.decoded.portnum not in (portnums_pb2.ADMIN_APP, portnums_pb2.ROUTING_APP)
                or (native, packet.decoded.request_id) not in self._sent
            ):
                return False
        except DecodeError:
            return False
        exchange = self._exchange
        if exchange is None:
            return True
        if self._binding() != self._profile or time.monotonic() >= self._deadline:
            await self.close()
            return True
        try:
            writing = exchange.write_started
            for outgoing in exchange.receive(frame):
                await self._send(writer, outgoing, "checking" if writing else "writing")
            if exchange.result is not None:
                result = exchange.result
                if result.state in ("verified", "read"):
                    await self._finish("verified", result.code, result.long_name, result.revision)
                elif result.state == "mismatch":
                    await self._finish(
                        "rejected", "owner_readback_mismatch", result.long_name, result.revision
                    )
                else:
                    await self._finish(
                        "unknown" if result.state == "unknown" else "rejected",
                        result.code,
                        result.long_name,
                        result.revision,
                    )
        except ValueError, SQLAlchemyError:
            await self.close()
        return True

    async def _finish(
        self, state: OwnerEnd, code: str | None, name: str | None, revision: str | None
    ) -> None:
        assert self._job is not None and self._profile is not None
        try:
            await asyncio.to_thread(
                self._repo.finish,
                self._job.id,
                self._profile,
                self._generation,
                self._epoch,
                state,
                code,
                name,
                revision,
            )
        finally:
            self._job = self._profile = self._exchange = None
            self._mutated = False
            self._unlock()

    def _unlock(self) -> None:
        self._locked = False
        self._lock.release()

    async def close(self) -> None:
        if self._job is not None:
            # The durable deadline settles the attempt if storage is unavailable.
            with suppress(SQLAlchemyError):
                await self._finish(
                    "unknown" if self._mutated else "rejected",
                    "owner_exchange_interrupted",
                    None,
                    None,
                )
