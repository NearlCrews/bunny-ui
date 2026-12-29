"""Stopped storage refuses new receipts without writing, and still answers for old ones."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.domain.observations import IdempotencyConflict
from bunnyui.domain.retention import StorageStage
from bunnyui.domain.sources import SourceError
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import StorageProbe, read_storage_status, record_probe
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion_maintenance import LATE_BEYOND_WINDOW, STORAGE_LIMIT
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceCoverageRow

from backend.tests.maintenance_ingestion.support import (
    HOUR,
    admit_and_finish,
    coverage,
    finish,
    open_day,
    press,
    receipt,
)
from backend.tests.meshcore import test_projection as mesh
from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, seed
from backend.tests.retention.support import count, set_floors

pytestmark = pytest.mark.integration
PAUSED = "storage_admission_paused"
NEW_RECORDS = 1000


def fill(database: Database) -> StorageStage:
    return press(database, 970)


def breach_reserve(database: Database) -> StorageStage:
    """Leave less free space than the reserve, although the byte limit is far away."""
    press(database, 100)
    with database.session() as session:
        record_probe(session, StorageProbe(NOW, 100, 0, 99))
        return read_storage_status(session).pressure.stage


def stored(database: Database) -> tuple[int, int, int]:
    return (
        count(database, IngestionReceiptRow),
        count(database, CommittedWork),
        count(database, SourceCoverageRow),
    )


@pytest.mark.parametrize("stop", [fill, breach_reserve])
def test_many_new_records_leave_no_rows_while_storage_is_stopped(
    database: Database, stop: Callable[[Database], StorageStage]
) -> None:
    repository = seed(database)
    repository.append(delivery("admitted", observation()))
    assert stop(database) is StorageStage.STOPPED
    before = stored(database)
    for index in range(NEW_RECORDS):
        data = replace(observation(NOW + timedelta(seconds=index)), packet_id=index + 1)
        with pytest.raises(SourceError) as refused:
            repository.append(delivery(f"new-{index}", data, delayed=index % 2 == 0))
        assert (refused.value.code, refused.value.status) == (PAUSED, 503)
    assert stored(database) == before


def test_meshcore_records_follow_the_same_pause(database: Database) -> None:
    repository = mesh.seed(database)
    fill(database)
    before = stored(database)
    item = mesh.delivery("companion", mesh.heard())
    with pytest.raises(SourceError, match=PAUSED):
        repository.append(item)
    assert stored(database) == before
    press(database, 500)
    assert mesh.apply(database, repository, item)["status"] == "projected"


def test_known_receipts_are_still_recognized_exactly(database: Database) -> None:
    repository = seed(database)
    open_day(database, NOW)
    projected, waiting, dropped = (
        delivery(name, replace(observation(), packet_id=index))
        for index, name in enumerate(("projected", "waiting", "dropped"), 1)
    )
    admit_and_finish(database, repository, projected)
    repository.append(waiting)
    work_id = repository.append(dropped).work_id
    fill(database)
    assert finish(database, work_id)["reason"] == STORAGE_LIMIT
    before = stored(database)
    for item in (projected, waiting, dropped):
        assert repository.append(item).duplicate
        assert repository.append(replace(item, delayed=True)).duplicate
        with pytest.raises(IdempotencyConflict):
            repository.append(replace(item, observation=replace(item.observation, hop_limit=1)))
    assert stored(database) == before


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"generation": 6}, "ingestion_fenced"),
        ({"network_id": "other-network"}, "ingestion_fenced"),
        ({"restore_epoch": "previous-restore-epoch"}, "ingestion_restore_epoch"),
        ({"origin_generation": 6, "delayed": True}, "ingestion_origin_unknown"),
        ({"network_id": "other-network", "delayed": True}, "ingestion_fenced"),
        ({"observation": mesh.heard()}, "ingestion_protocol_mismatch"),
    ],
)
def test_every_fence_precedes_the_pause(
    database: Database, changes: dict[str, Any], code: str
) -> None:
    repository = seed(database)
    fill(database)
    item = replace(delivery("fenced", observation()), **changes)
    with pytest.raises(SourceError) as refused:
        repository.append(item)
    assert refused.value.code == code


def test_a_disabled_source_is_fenced_before_the_pause(database: Database) -> None:
    repository = seed(database)
    fill(database)
    with database.session() as session:
        source = session.get(SourceConfigurationRow, "fictional-source")
        assert source is not None
        source.settings = {**source.settings, "enabled": False}
    with pytest.raises(SourceError, match="ingestion_fenced"):
        repository.append(delivery("disabled", observation()))


def test_a_paused_record_is_accepted_after_recovery(database: Database) -> None:
    repository = seed(database)
    open_day(database, NOW)
    fill(database)
    item = delivery("paused", observation(NOW - HOUR), delayed=True)
    for _attempt in range(3):
        with pytest.raises(SourceError, match=PAUSED):
            repository.append(item)
    press(database, 960)
    result = repository.append(item)
    assert not result.duplicate
    assert finish(database, result.work_id)["status"] == "projected"
    row = receipt(database, "paused")
    assert (row.ingest_class, row.received_at) == ("delayed", NOW - HOUR)
    assert coverage(database, "loss") == []


def test_a_pause_that_outlasts_the_late_window_ends_in_a_visible_loss(database: Database) -> None:
    repository = seed(database)
    fill(database)
    item = delivery("too-late", observation(NOW - HOUR), delayed=True)
    with pytest.raises(SourceError, match=PAUSED):
        repository.append(item)
    set_floors(database, late_floor=NOW, detail_floor=NOW - timedelta(days=1))
    press(database, 500)
    assert admit_and_finish(database, repository, item)["reason"] == LATE_BEYOND_WINDOW
    (loss,) = coverage(database, "loss")
    assert loss[0] == NOW - HOUR and loss[-1] == 1
