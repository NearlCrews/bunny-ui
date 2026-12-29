"""Admission resumes after storage recovers, even when free space was never measured."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.retention import StoragePolicy, StorageStage
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import (
    StorageProbe,
    probe_storage,
    read_policy,
    read_storage_status,
    record_probe,
    save_policy,
)
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.models import RuntimeState

from backend.tests.maintenance_ingestion.support import admit_and_finish, open_day
from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, seed
from backend.tests.mqtt.test_observation_collector import Admissions, collector
from backend.tests.mqtt.test_observation_collector import delivery as collected
from backend.tests.retention.support import SOURCE, count

pytestmark = pytest.mark.integration


def stage(database: Database) -> StorageStage:
    with database.session() as session:
        return read_storage_status(session).pressure.stage


def allow(database: Database, limit_bytes: int) -> None:
    with database.session() as session:
        _, revision = read_policy(session)
        save_policy(session, StoragePolicy(limit_bytes, 0), revision)


def measure(database: Database) -> None:
    """Measure the real database, without the optional free-space mount."""
    with database.session() as session:
        probe = probe_storage(session, None, utc_now())
        assert probe.database_bytes is not None and "free_space" in probe.unknown
        record_probe(session, probe)


def use(database: Database, database_bytes: int) -> None:
    with database.session() as session:
        record_probe(session, StorageProbe(NOW, database_bytes, 0, None))


def fill_measured(database: Database) -> None:
    allow(database, 1)
    measure(database)


def raise_limit(database: Database) -> None:
    allow(database, 2**62)
    assert stage(database) is StorageStage.UNKNOWN
    measure(database)


def fill(database: Database) -> None:
    allow(database, 1000)
    use(database, 970)


def free_database_space(database: Database) -> None:
    use(database, 100)


@pytest.mark.parametrize(
    ("stop", "recover"), [(fill_measured, raise_limit), (fill, free_database_space)]
)
def test_admission_resumes_without_a_free_space_measurement(
    database: Database, stop: Callable[[Database], None], recover: Callable[[Database], None]
) -> None:
    repository = seed(database)
    open_day(database, NOW)
    stop(database)
    assert stage(database) is StorageStage.STOPPED
    item = delivery("paused", observation())
    with pytest.raises(SourceError, match="storage_admission_paused"):
        repository.append(item)
    recover(database)
    # The unknown free space is reported, and it no longer refuses the record.
    assert stage(database) is StorageStage.UNKNOWN
    assert admit_and_finish(database, repository, item)["status"] == "projected"


def test_a_collector_empties_its_spool_after_recovery(database: Database, tmp_path: Path) -> None:
    repository = seed(database)
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        epoch = str(state.epoch)
    worker = collector(tmp_path, Admissions(), source=SOURCE)
    worker.ingestion = repository
    worker.source = replace(worker.source, generation=7, epoch=epoch)
    worker.spool = ObservationSpool(tmp_path / "database", epoch=epoch)
    at = utc_now() - timedelta(minutes=5)
    for packet_id in (1, 2):
        item = collected(f"waiting-{packet_id}", packet_id, at=at + timedelta(seconds=packet_id))
        assert worker.spool.append(
            replace(
                item,
                source_id=SOURCE,
                generation=7,
                origin_generation=7,
                network_id="fictional-network",
                restore_epoch=epoch,
            )
        )
    fill(database)
    asyncio.run(worker.drain_once())
    assert worker.spool.stats(SOURCE).records == 2
    assert count(database, IngestionReceiptRow) == 0

    free_database_space(database)
    asyncio.run(worker.drain_once())
    assert worker.spool.stats(SOURCE).records == 0 and worker.spool.gaps() == ()
    assert count(database, IngestionReceiptRow) == 2
