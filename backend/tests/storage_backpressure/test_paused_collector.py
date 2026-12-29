"""A collector holds its bounded spool while storage pauses admission, then resumes it."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observations import WorkReceipt, utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.models import RuntimeState

from backend.tests.maintenance_ingestion.support import press, receipt
from backend.tests.mqtt.test_ingestion import seed
from backend.tests.mqtt.test_observation_collector import (
    EPOCH,
    SOURCE,
    Admissions,
    collector,
    delivery,
    from_mqtt,
    packet,
)
from backend.tests.retention.support import count


class PausableAdmissions(Admissions):
    """Raise one chosen error for new receipts, after the lookup of existing ones."""

    def __init__(self, error: SourceError | None = None) -> None:
        super().__init__()
        self.error = error or SourceError("storage_admission_paused", 503)
        self.paused = True
        self.attempts: list[str] = []

    def append(self, delivery: IngestionDelivery) -> WorkReceipt:
        self.attempts.append(delivery.receipt_id)
        if self.paused and (delivery.source_id, delivery.receipt_id) not in self.rows:
            raise self.error
        return super().append(delivery)


@pytest.mark.parametrize("delayed", [False, True])
def test_a_paused_record_is_neither_acknowledged_nor_reported_as_admitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delayed: bool
) -> None:
    worker = collector(tmp_path, PausableAdmissions())
    admitted: list[IngestionDelivery] = []
    monkeypatch.setattr(worker, "on_admitted", admitted.append)
    item = delivery("paused", 50)
    assert worker.spool.append(item)
    before = worker.spool.stats(SOURCE)
    attempt = replace(item, delayed=delayed)
    assert worker._admit(attempt) is False  # pyright: ignore[reportPrivateUsage]
    assert admitted == [] and worker.spool.stats(SOURCE) == before
    assert before.records == 1 and worker.spool.gaps() == ()


def test_paused_records_wait_in_order_and_resume_as_delayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admissions = PausableAdmissions()
    worker = collector(tmp_path, admissions)
    admitted: list[IngestionDelivery] = []
    monkeypatch.setattr(worker, "on_admitted", admitted.append)

    async def check() -> None:
        for packet_id in (50, 51, 52):
            await worker.on_decoded(from_mqtt(packet(packet_id=packet_id)), utc_now())
        for _ in range(3):
            await worker.drain_once()
        # Each pass tries the head only, and nothing behind it is lost.
        assert len(admissions.attempts) == 3 and len(set(admissions.attempts)) == 1
        assert admitted == [] and worker.fresh == {}
        stats = worker.spool.stats(SOURCE)
        assert (stats.records, stats.dropped) == (3, 0) and worker.spool.gaps() == ()
        await worker.report()
        assert worker.health.spool_records == 3 and worker.health.dropped == 0
        waiting = worker.spool.pending(SOURCE, 1)
        admissions.paused = False
        await worker.drain_once()
        assert admitted == admissions.items == list(waiting)

    asyncio.run(check())
    assert [item.observation.packet_id for item in admitted] == [50, 51, 52]
    assert all(item.delayed for item in admitted)
    assert worker.spool.stats(SOURCE).records == 0 and worker.spool.gaps() == ()


def test_a_pause_does_not_end_the_source_session(tmp_path: Path) -> None:
    admissions = PausableAdmissions()
    worker = collector(tmp_path, admissions)
    assert worker.spool.append(delivery("waiting", 50))
    stop = asyncio.Event()

    async def receive() -> None:
        await worker.on_decoded(from_mqtt(packet(packet_id=51)), utc_now())
        await asyncio.Event().wait()

    async def check() -> None:
        session = asyncio.create_task(worker.run_session(stop, lambda: None, receive))
        try:
            async with asyncio.timeout(30):
                while len(admissions.attempts) < 3:
                    assert not session.done()
                    await asyncio.sleep(0.05)
                assert admissions.items == []
                admissions.paused = False
                while len(admissions.items) < 2:
                    assert not session.done()
                    await asyncio.sleep(0.05)
        finally:
            stop.set()
            await session

    asyncio.run(check())
    assert [item.observation.packet_id for item in admissions.items] == [50, 51]
    assert worker.spool.stats(SOURCE).records == 0
    assert worker.health.reconnects == 0 and worker.local_dropped == 0


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("code", ["ingestion_fenced", "source_service_unavailable"])
def test_other_source_errors_still_end_the_session(
    tmp_path: Path, code: str, delayed: bool
) -> None:
    worker = collector(tmp_path, PausableAdmissions(SourceError(code, 503)))
    item = delivery("refused", 50)
    if delayed:
        assert worker.spool.append(item)
    else:
        worker.queue.put_nowait(item)
    with pytest.raises(SourceError, match=code):
        asyncio.run(worker.drain_once())
    assert worker.spool.stats(SOURCE).records == 1 and worker.spool.gaps() == ()


def test_a_long_pause_stays_within_the_spool_budget_and_counts_what_it_evicts(
    tmp_path: Path,
) -> None:
    total, budget = 60, 8192
    admissions = PausableAdmissions()
    worker = collector(tmp_path, admissions)
    worker.spool = ObservationSpool(tmp_path / "small", maximum_bytes=budget, epoch=EPOCH)

    async def check() -> None:
        for packet_id in range(1, total + 1):
            await worker.on_decoded(from_mqtt(packet(packet_id=packet_id)), utc_now())
            await worker.drain_once()
            assert worker.spool.stats(SOURCE).bytes <= budget
        kept = worker.spool.stats(SOURCE).records
        assert 0 < kept < total and admissions.items == []
        (gap,) = worker.spool.gaps()
        assert (gap["reason"], gap["count"]) == ("spool_evicted", total - kept)
        admissions.paused = False
        await worker.drain_once()
        newest = list(range(total - kept + 1, total + 1))
        assert [item.observation.packet_id for item in admissions.items] == newest

    asyncio.run(check())


@pytest.mark.integration
def test_stopped_storage_holds_the_spool_and_recovery_admits_it_late(
    database: Database, tmp_path: Path
) -> None:
    repository = seed(database)
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        epoch = str(state.epoch)
    worker = collector(tmp_path, Admissions(), source="fictional-source")
    worker.ingestion = repository
    at = utc_now() - timedelta(minutes=5)
    items = [
        replace(
            delivery(name, packet_id, at=at + timedelta(seconds=packet_id)),
            source_id="fictional-source",
            generation=7,
            origin_generation=7,
            network_id="fictional-network",
            restore_epoch=epoch,
        )
        for packet_id, name in enumerate(("committed", "waiting-1", "waiting-2"), 1)
    ]
    worker.source = replace(worker.source, generation=7, epoch=epoch)
    worker.spool = ObservationSpool(tmp_path / "database", epoch=epoch)
    # This receipt was committed just before its acknowledgement was interrupted.
    repository.append(items[0])
    press(database, 970)
    for item in items:
        assert worker.spool.append(item)
    for _ in range(3):
        asyncio.run(worker.drain_once())
        # An exact retry needs no new storage, so only the new records wait.
        assert worker.spool.stats("fictional-source").records == 2
        assert count(database, IngestionReceiptRow) == 1
    assert worker.spool.gaps() == ()

    press(database, 500)
    asyncio.run(worker.drain_once())
    assert worker.spool.stats("fictional-source").records == 0
    assert count(database, IngestionReceiptRow) == 3
    for item in items[1:]:
        row = receipt(database, item.receipt_id)
        assert row.ingest_class == "delayed" and row.received_at == item.observation.received_at
