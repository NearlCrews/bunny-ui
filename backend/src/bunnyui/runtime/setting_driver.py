"""Drive typed settings operations from a collector's existing read loop."""

import asyncio
import hmac
import secrets
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import suppress

from bunnyui.domain.owner_management import (
    REMOTE_EXCHANGE_SECONDS,
    OwnerEnd,
    OwnerJob,
    OwnerProfile,
    OwnerStage,
)
from bunnyui.domain.setting_exchange import SettingExchange
from bunnyui.ports.commands import CommandWriter
from bunnyui.storage.owner_management import PostgresOwnerManagement
from sqlalchemy.exc import SQLAlchemyError


class SettingDriver[Frame](ABC):
    """Claim one operation at a time, and authorize each frame that its exchange sends."""

    def __init__(
        self,
        repository: PostgresOwnerManagement,
        generation: int,
        epoch: str,
        lock: asyncio.Lock,
        binding: Callable[[], OwnerProfile | None],
        *,
        waiting: Callable[[], bool],
        changed: Callable[[], None],
    ) -> None:
        self._repo, self._generation, self._epoch = repository, generation, epoch
        self._lock, self._binding = lock, binding
        self._waiting, self._changed = waiting, changed
        self._key = b""
        self._next_poll = self._deadline = 0.0
        self._profile: OwnerProfile | None = None
        self._job: OwnerJob | None = None
        self._exchange: SettingExchange[Frame] | None = None
        self._mutated = False
        self._locked = False

    def new_connection(self) -> None:
        # A read from an earlier connection cannot authorize a change after a reconnect.
        self._key = secrets.token_bytes(32)

    @property
    def active(self) -> bool:
        return self._exchange is not None

    async def poll(self, writer: CommandWriter) -> None:
        now = time.monotonic()
        if self.active:
            if self._profile != self._binding():
                await self.close()
            elif now >= self._deadline:
                await self.close(expired=True)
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
            self._exchange = self._open(job, profile)
            if job.remote is not None:
                # The lock protects the connected radio's own settings. A message from a phone
                # app must not wait, and expire, while a radio on the mesh stays quiet.
                self._unlock()
            self._deadline = now + (30 if job.remote is None else REMOTE_EXCHANGE_SECONDS)
            stage = "restarting" if job.expected_section else "reading"
            await self._send(writer, self._exchange.start(), stage)
        except ValueError, SQLAlchemyError:
            # A lost claim or stage update can never authorize a radio write.
            await self.close()
        finally:
            if self._job is None and self._locked:
                self._unlock()

    def _revision_key(self, job: OwnerJob, profile: OwnerProfile) -> bytes:
        # A new enrollment needs a fresh read even on the same radio and connection.
        binding = f"{profile.native_id}:{job.enrollment_revision}"
        return hmac.digest(self._key, binding.encode(), "sha256")

    @abstractmethod
    def _open(self, job: OwnerJob, profile: OwnerProfile) -> SettingExchange[Frame]:
        """Build the exchange for one operation. Its first frame is always a read."""

    async def _write(self, writer: CommandWriter, body: bytes) -> None:
        await writer.write(body)

    async def _advance(self, stage: OwnerStage, section: str | None = None) -> bool:
        assert self._profile is not None and self._job is not None
        return await asyncio.to_thread(
            self._repo.advance,
            self._job.id,
            self._profile,
            self._generation,
            self._epoch,
            stage,
            section,
        )

    async def _send(self, writer: CommandWriter, body: bytes, stage: OwnerStage) -> None:
        assert self._profile is not None and self._job is not None
        remote = self._job.remote is not None
        if (
            not await self._advance(stage)
            or self._profile != self._binding()
            or time.monotonic() >= self._deadline
        ):
            await self.close()
            return
        if stage == "writing":
            self._mutated = True
        await self._write(writer, body)
        # Only the connected radio's own settings have to be read again.
        if stage == "writing" and not remote:
            self._changed()

    async def answer(self, writer: CommandWriter, frame: Frame) -> None:
        """Give the open exchange one frame from the radio."""
        exchange = self._exchange
        if exchange is None:
            return
        if self._binding() != self._profile or time.monotonic() >= self._deadline:
            await self.close()
            return
        try:
            wrote = exchange.write_started
            for outgoing in exchange.receive(frame):
                # A read can take more than one request. Only a write moves the stage on.
                writes = exchange.write_started
                stage = "checking" if wrote else "writing" if writes else "reading"
                await self._send(writer, outgoing, stage)
            if exchange.result is not None:
                result = exchange.result
                if result.state == "restarting":
                    # The next connection checks the setting after the radio restarted.
                    if await self._advance("restarting", result.section):
                        self._release()
                    else:
                        await self.close()
                elif result.state in ("verified", "read"):
                    await self._finish("verified", result.code, result.value, result.revision)
                elif result.state == "mismatch":
                    await self._finish(
                        "rejected", "owner_readback_mismatch", result.value, result.revision
                    )
                else:
                    await self._finish(
                        "unknown" if result.state == "unknown" else "rejected",
                        result.code,
                        result.value,
                        result.revision,
                    )
        except ValueError, SQLAlchemyError:
            await self.close()

    async def _finish(
        self, state: OwnerEnd, code: str | None, value: str | int | None, revision: str | None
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
                value,
                revision,
            )
        finally:
            self._release()

    def _release(self) -> None:
        self._job = self._profile = self._exchange = None
        self._mutated = False
        if self._locked:
            self._unlock()

    def _unlock(self) -> None:
        self._locked = False
        self._lock.release()

    async def close(self, *, expired: bool = False) -> None:
        if self._job is not None and self._job.expected_section is not None:
            # Only a read was lost. Another connection can repeat it until the deadline.
            self._release()
        elif self._job is not None:
            # The durable deadline settles the attempt if storage is unavailable.
            with suppress(SQLAlchemyError):
                await self._finish(
                    "unknown" if self._mutated else "rejected",
                    # The connection was fine. The radio beyond it stayed quiet.
                    "owner_remote_silent"
                    if expired and self._job.remote is not None
                    else "owner_exchange_interrupted",
                    None,
                    None,
                )
