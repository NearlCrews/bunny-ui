"""Shared bounded metadata collection, durable replay, and status submission."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from bunnyui.domain.ingestion import DecodeResult, IngestionDelivery, ReceivedMessage
from bunnyui.domain.observations import IdempotencyConflict, utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError, SourceHealth
from bunnyui.ports.source_runtime import SourceStatusSink
from bunnyui.ports.sources import IngestionSink
from bunnyui.runtime.spool import ObservationSpool, SpoolError
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from sqlalchemy.exc import SQLAlchemyError

QUEUE_CAPACITY = 256
# The text of this many messages waits in memory, for this long, while admission is closed.
TEXT_CAPACITY = 500
TEXT_SECONDS = 24 * 3600


class ObservationCollector:
    def __init__(
        self,
        source: RuntimeSource,
        spool: ObservationSpool,
        ingestion: IngestionSink,
        runtime: SourceStatusSink,
        admission_allowed: Callable[[], bool],
        *,
        fingerprinter: HmacObservationFingerprinter,
    ) -> None:
        self.source, self.spool = source, spool
        self.ingestion, self.runtime = ingestion, runtime
        self.admission_allowed = admission_allowed
        self.fingerprinter = fingerprinter
        self.queue: asyncio.Queue[IngestionDelivery] = asyncio.Queue(QUEUE_CAPACITY)
        self.health = SourceHealth(state="connecting", reconnects=max(0, source.generation - 1))
        self.transport_state = "connecting"
        self.transport_dropped: int = 0
        self.local_dropped: int = 0
        self.callback_received: int = 0
        self.pending_spool: IngestionDelivery | None = None
        self.fresh: dict[str, IngestionDelivery] = {}
        # The spool holds no text. This memory supplies it again after a short outage.
        self.texts: OrderedDict[str, tuple[float, ReceivedMessage]] = OrderedDict()
        self.losses: dict[str, tuple[datetime, datetime, int]] = {}
        self.loss_receipts: dict[str, dict[str, Any]] = {}
        self.limited_until = 0.0
        self.last_status_at = utc_now()

    @property
    def serves_apps(self) -> bool:
        return False

    async def on_decoded(self, result: DecodeResult, received_at: datetime) -> None:
        self.callback_received += 1
        self.health = replace(
            self.health,
            received=max(self.health.received, self.callback_received),
            last_received_at=received_at,
        )
        if result.observation is None:
            self.health = replace(self.health, invalid=self.health.invalid + 1)
            return
        # The plugin digest is transient. Nothing queued beyond this point, and so
        # nothing spooled or admitted, carries an unkeyed decoded identity.
        observation = self.fingerprinter.protect(result.observation)
        opaque = observation.decode_state in {
            "encrypted_no_matching_key",
            "encrypted_to_other_node",
        }
        decoded = observation.decode_state in {
            "decoded_by_gateway",
            "decrypted_by_hoptrellis",
            "decoded_by_radio",
        }
        # A map report describes a node. Storage does not count it as traffic either.
        traffic = observation.ingest_class in {"live", "delayed"} and not observation.is_map_report
        self.health = replace(
            self.health,
            opaque=self.health.opaque + int(opaque),
            decoded=self.health.decoded + int(decoded),
            invalid=self.health.invalid + int(not opaque and not decoded),
            traffic_received=self.health.traffic_received + int(traffic),
        )
        item = IngestionDelivery(
            self.source.id,
            self.source.generation,
            self.source.generation,
            self.source.settings.network_id,
            uuid4().hex,
            observation,
            restore_epoch=self.source.epoch,
        )
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self.local_dropped += 1
            self._loss("queue_full", received_at, received_at + timedelta(microseconds=1))

    def _loss(self, reason: str, since: datetime, until: datetime, count: int = 1) -> None:
        until = max(until, since + timedelta(microseconds=1))
        previous = self.losses.get(reason)
        self.losses[reason] = (
            min(since, previous[0]) if previous else since,
            max(until, previous[1]) if previous else until,
            count + (previous[2] if previous else 0),
        )
        self.limited_until = time.monotonic() + 30

    def _admit(self, item: IngestionDelivery) -> bool:
        if not self.admission_allowed():
            return False
        try:
            self.ingestion.append(item)
        except SQLAlchemyError:
            return False
        except IdempotencyConflict:
            # A replayed receipt was already committed with different contents.
            # Count it once and keep later records moving. A fresh conflict is a
            # live identity defect, so it must still end the session.
            if not item.delayed:
                raise
            self.spool.quarantine(item, "receipt_conflict")
            return True
        except SourceError as error:
            if error.code == "storage_admission_paused":
                # The bounded spool keeps this record for a later attempt. The source
                # itself is healthy, so its session continues.
                return False
            if item.delayed and error.code in {
                "ingestion_restore_epoch",
                "ingestion_origin_unknown",
            }:
                self.spool.quarantine(item, "restore_quarantine")
                return True
            raise
        self.texts.pop(item.receipt_id, None)
        self.on_admitted(item)
        self.spool.acknowledge(item.source_id, item.receipt_id)
        return True

    def on_admitted(self, item: IngestionDelivery) -> None:
        """Observe durable admission, excluding quarantined or failed receipts."""

    async def capture_once(self) -> None:
        # An unspooled head can precede a full queue. Counting it lets the final
        # pass finish both, while an active receiver still cannot extend a pass.
        for _ in range(QUEUE_CAPACITY + int(self.pending_spool is not None)):
            if self.pending_spool is None:
                try:
                    self.pending_spool = self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            item = self.pending_spool
            stored = await asyncio.to_thread(self.spool.append, item)
            if stored:
                self._remember_text(item)
            if stored and self.admission_allowed():
                self.fresh[item.receipt_id] = item
                while len(self.fresh) > QUEUE_CAPACITY:
                    self.fresh.pop(next(iter(self.fresh)))
            self.pending_spool = None
        await self.flush_losses()

    def _remember_text(self, item: IngestionDelivery) -> None:
        message = item.observation.message
        if message is None:
            return
        now = time.monotonic()
        self.texts[item.receipt_id] = now, message
        while self.texts:
            oldest = next(iter(self.texts))
            if len(self.texts) <= TEXT_CAPACITY and now - self.texts[oldest][0] <= TEXT_SECONDS:
                break
            del self.texts[oldest]

    def _with_text(self, item: IngestionDelivery) -> IngestionDelivery:
        """Return a spooled record with its text, if this process still remembers it."""
        held = self.texts.get(item.receipt_id)
        if held is None or time.monotonic() - held[0] > TEXT_SECONDS:
            return item
        return replace(item, observation=replace(item.observation, message=held[1]))

    async def flush_losses(self) -> None:
        for reason, (since, until, count) in tuple(self.losses.items()):
            payload = self.loss_receipts.setdefault(
                reason,
                dict(
                    gap_id=uuid4().hex,
                    source_id=self.source.id,
                    restore_epoch=self.source.epoch,
                    since=since.isoformat(),
                    until=until.isoformat(),
                    count=count,
                    reason=reason,
                ),
            )
            since, until, count = (
                datetime.fromisoformat(payload["since"]),
                datetime.fromisoformat(payload["until"]),
                payload["count"],
            )
            try:
                await asyncio.to_thread(
                    self.spool.record_gap,
                    self.source.id,
                    since,
                    until,
                    count,
                    reason,
                    payload["gap_id"],
                )
            except SpoolError:
                if not self.admission_allowed():
                    continue
                try:
                    if not await asyncio.to_thread(self.runtime.submit_gap, payload):
                        continue
                except SQLAlchemyError, SourceError:
                    continue
            current = self.losses[reason]
            if current[2] == count:
                del self.losses[reason]
            else:
                self.losses[reason] = (current[0], current[1], current[2] - count)
            del self.loss_receipts[reason]

    async def replay_once(self) -> None:
        if not self.admission_allowed():
            self.fresh.clear()
            return
        # Replay old receipts first. Only records first attempted in this call
        # retain the live ingest class; retries are historical delayed records.
        for item in await asyncio.to_thread(
            self.spool.pending, self.source.id, self.source.generation
        ):
            # SQLite can commit before capture resumes to register this receipt and its text.
            if self.pending_spool is not None and self.pending_spool.receipt_id == item.receipt_id:
                break
            fresh = self.fresh.pop(item.receipt_id, None)
            if not await asyncio.to_thread(self._admit, fresh or self._with_text(item)):
                self.fresh.clear()
                break

    async def drain_once(self) -> None:
        await self.capture_once()
        await self.replay_once()

    async def report(self) -> None:
        try:
            stats = await asyncio.to_thread(self.spool.stats, self.source.id)
            spool_records = stats.records
        except SpoolError:
            spool_records = self.health.spool_records
        dropped = self.transport_dropped + self.local_dropped
        health = replace(
            self.health,
            state="limited"
            if (
                time.monotonic() < self.limited_until
                or self.health.probe_coverage_limited
                or self.health.radio_time_untrusted
            )
            and self.transport_state in {"subscribed", "connected"}
            else self.transport_state,
            spool_records=spool_records,
            dropped=dropped,
        )
        self.health = health
        if not self.admission_allowed():
            return
        try:
            if not await asyncio.to_thread(self.runtime.health, self.source, health):
                raise SourceError("ingestion_fenced", 409)
        except SQLAlchemyError:
            return

    async def run_session(
        self,
        stop: asyncio.Event,
        heartbeat: Callable[[], None],
        receive: Callable[[], Awaitable[None]],
    ) -> None:
        async def capture() -> None:
            while not stop.is_set():
                with suppress(SpoolError):
                    await self.capture_once()
                await asyncio.sleep(0.1)

        async def pulse() -> None:
            while not stop.is_set():
                heartbeat()
                await asyncio.sleep(0.2)

        async def admission() -> None:
            reported = 0.0
            while not stop.is_set():
                with suppress(SpoolError):
                    await self.replay_once()
                if time.monotonic() - reported >= 5:
                    await self.report()
                    reported = time.monotonic()
                await asyncio.sleep(0.2)

        async def collect() -> None:
            await receive()

        collection = asyncio.create_task(collect())
        stopping = asyncio.create_task(stop.wait())
        background = [asyncio.create_task(callback()) for callback in (capture, pulse, admission)]
        try:
            done, _ = await asyncio.wait(
                (collection, stopping, *background), return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                await task
        finally:
            stop.set()
            collection.cancel()
            await asyncio.gather(collection, return_exceptions=True)
            await stopping
            # Let bounded SQLite writes finish before retrying the same head.
            # Canceling a to_thread await alone does not stop its filesystem IO.
            _, pending = await asyncio.wait(background, timeout=3)
            for task in pending:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            # Preserve the finite in-memory tail even when the database is down.
            # The receiver has stopped, so one pass covers the head and queue.
            try:
                await self.capture_once()
            except SpoolError:
                tail = [self.pending_spool] if self.pending_spool is not None else []
                self.pending_spool = None
                while not self.queue.empty():
                    tail.append(self.queue.get_nowait())
                if tail:
                    self.local_dropped += len(tail)
                    times = [item.observation.received_at for item in tail]
                    self._loss(
                        "spool_unavailable",
                        min(times),
                        max(times) + timedelta(microseconds=1),
                        len(tail),
                    )
                await self.flush_losses()
            await self.report()
