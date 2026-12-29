"""Receive order of cached records when unchanged repeats and late changes interleave."""

import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import permutations

import pytest
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    PositionSample,
    TelemetryValue,
)
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import TimeRange, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    IngestionReceiptRow,
    ObservationHistoryRow,
    PositionCandidateRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion import PostgresIngestionRepository, project_observation
from bunnyui.storage.observations import PostgresObservationRepository
from sqlalchemy import delete, select

from backend.tests.data.test_history_growth import AWAY, HOME, NETWORK, SENDER, SOURCE, project
from backend.tests.meshcore import test_advert_authentication as mesh
from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, read, seed

pytestmark = pytest.mark.integration
FIX = NOW - timedelta(days=1)
LIVE = PositionSample(46.5, -81.5, 32)
OTHER = PositionSample(44.25, -82.25, 32)


def at(minutes: int) -> datetime:
    return NOW + timedelta(minutes=minutes)


def cached_node(minutes: int, sample: PositionSample) -> MeshObservation:
    return replace(
        observation(at(minutes)),
        packet_id=0,
        packet_type="position",
        port=3,
        ingest_class="device_cache",
        connection="tcp",
        rssi_dbm=None,
        snr_db=None,
        notes=("direct_radio_report", "radio_node_database_snapshot"),
        position=replace(sample, origin="device_cache", fix_time=FIX),
        # The radio's last-heard time moves although its saved values do not.
        reported_at=at(minutes) - timedelta(hours=1),
        reported_time_state="plausible",
    )


def cached_contact(minutes: int, sample: PositionSample) -> MeshObservation:
    position = replace(sample, origin="device_cache", fix_time=FIX)
    return replace(mesh.cached_contact(at(minutes)), position=position)


def meshcore_delivery(id: str, data: MeshObservation) -> IngestionDelivery:
    return IngestionDelivery(mesh.COMPANION, 7, 7, mesh.NETWORK, id, data)


@dataclass(frozen=True)
class Radio:
    node: str
    seed: Callable[[Database], PostgresIngestionRepository]
    record: Callable[[int, PositionSample], MeshObservation]
    deliver: Callable[[str, MeshObservation], IngestionDelivery]
    live: Callable[[int], MeshObservation]


MESHTASTIC = Radio(
    mesh_node_id(NETWORK, SENDER),
    seed,
    cached_node,
    delivery,
    lambda minutes: replace(observation(at(minutes)), position=LIVE),
)
MESHCORE = Radio(
    mesh.node(mesh.SENDER),
    mesh.seed,
    cached_contact,
    meshcore_delivery,
    lambda minutes: mesh.heard(mesh.advert(), at=at(minutes)),
)
RADIOS = pytest.mark.parametrize(
    "radio", [pytest.param(MESHTASTIC, id="meshtastic"), pytest.param(MESHCORE, id="meshcore")]
)
type Stored = list[tuple[int, float]]


def store(
    database: Database,
    repository: PostgresIngestionRepository,
    radio: Radio,
    minutes: int,
    sample: PositionSample,
) -> IngestionDelivery:
    item = radio.deliver(f"minute-{minutes}", radio.record(minutes, sample))
    assert not repository.append(item).duplicate
    project(database)
    return item


def history(database: Database) -> Stored:
    """List the receive minute and latitude of every stored record, in receive order."""
    with database.session() as session:
        rows = session.scalars(
            select(ObservationHistoryRow).order_by(ObservationHistoryRow.received_at)
        )
        return [
            (
                round((row.received_at - NOW).total_seconds() / 60),
                row.payload["position"]["latitude"],
            )
            for row in rows
        ]


def position_as_of(database: Database, radio: Radio, minutes: int) -> tuple[float, datetime | None]:
    period = TimeRange(at(minutes) - timedelta(seconds=30), at(minutes))
    result = PostgresObservationRepository(database).read_workspace(WorkspaceQuery(range=period))
    position = next(row.position for row in result.nodes if row.id == radio.node)
    assert position is not None
    return position.latitude, position.received_at


def receipt_row(database: Database, id: str) -> IngestionReceiptRow:
    with database.session() as session:
        row = session.scalar(
            select(IngestionReceiptRow).where(IngestionReceiptRow.receipt_id == id)
        )
        assert row is not None
        session.expunge(row)
        return row


def references(database: Database) -> list[tuple[int, bool]]:
    """List the receive minute of every referenced record, and whether history holds it."""
    with database.session() as session:
        rows = session.scalars(
            select(CachedReceiptRow).order_by(
                CachedReceiptRow.received_at, CachedReceiptRow.order_id
            )
        )
        return [
            (round((row.received_at - NOW).total_seconds() / 60), row.in_history) for row in rows
        ]


@RADIOS
@pytest.mark.parametrize("one_transaction", [False, True])
@pytest.mark.parametrize(
    ("records", "stored", "answers"),
    [
        pytest.param(
            ((0, HOME), (10, HOME), (20, HOME), (5, AWAY)),
            [0, 5, 10],
            ((3, HOME, 0), (7, AWAY, 5), (11, HOME, 10), (21, HOME, 10)),
            id="later-repeats",
        ),
        pytest.param(
            ((0, HOME), (10, HOME), (20, AWAY), (5, OTHER)),
            [0, 5, 10, 20],
            ((3, HOME, 0), (7, OTHER, 5), (11, HOME, 10), (21, AWAY, 20)),
            id="newer-change",
        ),
    ],
)
def test_first_repeat_after_a_late_change_restores_the_earlier_value(
    database: Database,
    radio: Radio,
    one_transaction: bool,
    records: tuple[tuple[int, PositionSample], ...],
    stored: list[int],
    answers: tuple[tuple[int, PositionSample, int], ...],
) -> None:
    repository = radio.seed(database)
    for minutes, sample in records:
        repository.append(radio.deliver(f"minute-{minutes}", radio.record(minutes, sample)))
        if not one_transaction:
            project(database)
    project(database)
    assert [minutes for minutes, _ in history(database)] == stored
    for minutes, sample, received in answers:
        assert position_as_of(database, radio, minutes) == (sample.latitude, at(received))


@RADIOS
@pytest.mark.parametrize("seed_value", [1, 2, 3])
def test_any_arrival_order_answers_as_receive_order_does(
    database: Database, radio: Radio, seed_value: int
) -> None:
    chooser = random.Random(seed_value)
    samples = {minutes: chooser.choice((HOME, HOME, AWAY, OTHER)) for minutes in range(0, 60, 5)}
    arrival = list(samples)
    chooser.shuffle(arrival)
    repository = radio.seed(database)
    for minutes in arrival:
        data = radio.record(minutes, samples[minutes])
        repository.append(radio.deliver(f"minute-{minutes}", data))
        if chooser.random() < 0.5:
            project(database)
    project(database)
    for minutes, sample in samples.items():
        assert position_as_of(database, radio, minutes + 1)[0] == sample.latitude
    changes = [
        minutes
        for minutes, sample in samples.items()
        if minutes == 0 or samples[minutes - 5] != sample
    ]
    assert {minutes for minutes, _ in history(database)} >= set(changes)
    assert len(references(database)) == len(samples)


@RADIOS
@pytest.mark.parametrize("order", [("home", "away"), ("away", "home")])
def test_equal_receive_times_break_ties_as_position_selection_does(
    database: Database, radio: Radio, order: tuple[str, str]
) -> None:
    repository = radio.seed(database)
    samples = {"home": HOME, "away": AWAY}

    def add(id: str, minutes: int, sample: PositionSample) -> None:
        repository.append(radio.deliver(id, radio.record(minutes, sample)))
        project(database)

    for name in order:
        add(name, 5, samples[name])
    first, last = sorted(
        samples, key=lambda name: ingestion_identity("position", receipt_row(database, name).id)
    )
    assert position_as_of(database, radio, 6) == (samples[last].latitude, at(5))
    # Only the value that the tie left in effect is unchanged when it repeats.
    add("same", 8, samples[last])
    assert [minutes for minutes, _ in history(database)] == [5, 5]
    add("other", 10, samples[first])
    assert [minutes for minutes, _ in history(database)] == [5, 5, 10]
    assert position_as_of(database, radio, 11) == (samples[first].latitude, at(10))


@RADIOS
def test_late_change_between_repeats_does_not_become_the_final_position(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    store(database, repository, radio, 0, HOME)
    repeated = store(database, repository, radio, 10, HOME)
    latest = receipt_row(database, "minute-10")
    assert history(database) == [(0, HOME.latitude)]
    # Only a reference outside history depends on its receipt.
    assert references(database) == [(0, True), (10, False)]

    late = store(database, repository, radio, 5, AWAY)
    assert history(database) == [(0, HOME.latitude), (5, AWAY.latitude), (10, HOME.latitude)]
    assert position_as_of(database, radio, 3) == (HOME.latitude, at(0))
    assert position_as_of(database, radio, 7) == (AWAY.latitude, at(5))
    assert position_as_of(database, radio, 11) == (HOME.latitude, at(10))
    assert references(database) == [(0, True), (5, True), (10, True)]

    # The stored repeat is the admitted receipt, and its own work did not run again.
    after = receipt_row(database, "minute-10")
    assert latest.projected_at is not None and after.projected_at == latest.projected_at
    assert after.drop_reason is None and after.payload == latest.payload
    with database.session() as session:
        row = session.get(ObservationHistoryRow, (at(10), latest.id))
        assert row is not None and row.payload == latest.payload
        assert (row.source_id, row.network_id) == (latest.source_id, latest.network_id)
        position_id = ingestion_identity("position", latest.id)
        candidate = session.scalar(
            select(PositionCandidateRow).where(PositionCandidateRow.received_at == at(10))
        )
        assert candidate is not None and str(candidate.id) == position_id
        # A repeat proves when the record was read, not when the position was measured.
        assert candidate.fix_time == candidate.observed_at == FIX

    # None of these records is traffic, and a retry adds nothing.
    receptions = read(database).receptions
    assert len(receptions) == 3 and not any(row.counts_as_traffic for row in receptions)
    for item in (repeated, late):
        assert repository.append(item).duplicate
    project(database)
    with database.session() as session:
        assert project_observation(session, {"receipt_id": latest.id})["status"] == "duplicate"
    assert references(database) == [(0, True), (5, True), (10, True)]
    store(database, repository, radio, 20, HOME)
    assert [minutes for minutes, _ in history(database)] == [0, 5, 10]
    assert references(database)[-1] == (20, False)


@RADIOS
@pytest.mark.parametrize("order", list(permutations((0, 5, 10))))
def test_every_arrival_order_stores_the_same_changes(
    database: Database, radio: Radio, order: tuple[int, ...]
) -> None:
    repository = radio.seed(database)
    for minutes in order:
        sample = AWAY if minutes == 5 else HOME
        repository.append(radio.deliver(f"minute-{minutes}", radio.record(minutes, sample)))
    # One transaction projects them all.
    project(database)
    assert history(database) == [(0, HOME.latitude), (5, AWAY.latitude), (10, HOME.latitude)]
    assert references(database) == [(0, True), (5, True), (10, True)]
    assert position_as_of(database, radio, 7) == (AWAY.latitude, at(5))
    assert position_as_of(database, radio, 11) == (HOME.latitude, at(10))


@RADIOS
def test_one_transaction_can_restore_successive_repeats(database: Database, radio: Radio) -> None:
    repository = radio.seed(database)
    for minutes in (0, 10, 5, 20, 15):
        sample = AWAY if minutes in {5, 15} else HOME
        repository.append(radio.deliver(f"minute-{minutes}", radio.record(minutes, sample)))
    project(database)
    assert [minutes for minutes, _ in history(database)] == [0, 5, 10, 15, 20]
    assert position_as_of(database, radio, 21) == (HOME.latitude, at(20))


@RADIOS
def test_repeats_enter_history_only_when_a_change_precedes_them(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    for minutes in (0, 10, 30, 20):
        store(database, repository, radio, minutes, HOME)
    # A change before the whole run leaves the first record of the run in place.
    store(database, repository, radio, -5, AWAY)
    assert history(database) == [(-5, AWAY.latitude), (0, HOME.latitude)]
    assert position_as_of(database, radio, 31) == (HOME.latitude, at(0))
    # The first repeat is restored alone, although three of them were admitted.
    store(database, repository, radio, 5, AWAY)
    assert [minutes for minutes, _ in history(database)] == [-5, 0, 5, 10]
    assert position_as_of(database, radio, 31) == (HOME.latitude, at(10))
    # A change that arrives in receive order needs no copy of the repeat before it.
    store(database, repository, radio, 40, HOME)
    store(database, repository, radio, 50, AWAY)
    assert [minutes for minutes, _ in history(database)] == [-5, 0, 5, 10, 50]
    # Repeats stay available after a newer change, so a second late one is also correct.
    store(database, repository, radio, 25, OTHER)
    assert [minutes for minutes, _ in history(database)] == [-5, 0, 5, 10, 25, 30, 50]
    assert references(database) == [
        (-5, True),
        (0, True),
        (5, True),
        (10, True),
        (20, False),
        (25, True),
        (30, True),
        (40, False),
        (50, True),
    ]


@RADIOS
def test_live_position_still_takes_precedence_over_a_restored_repeat(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    store(database, repository, radio, 0, HOME)
    live = radio.live(2)
    assert live.position is not None
    repository.append(radio.deliver("live", live))
    store(database, repository, radio, 10, HOME)
    store(database, repository, radio, 5, AWAY)
    assert [minutes for minutes, _ in history(database)] == [0, 2, 5, 10]
    assert position_as_of(database, radio, 1) == (HOME.latitude, at(0))
    for minutes in (3, 7, 11):
        assert position_as_of(database, radio, minutes) == (live.position.latitude, at(2))
    counted = [row for row in read(database).receptions if row.counts_as_traffic]
    assert [row.received_at for row in counted] == [at(2)]


@RADIOS
def test_missing_receipt_is_not_reconstructed(database: Database, radio: Radio) -> None:
    repository = radio.seed(database)
    store(database, repository, radio, 0, HOME)
    store(database, repository, radio, 10, HOME)
    with database.session() as session:
        session.execute(
            delete(IngestionReceiptRow).where(IngestionReceiptRow.receipt_id == "minute-10")
        )
    store(database, repository, radio, 5, AWAY)
    assert history(database) == [(0, HOME.latitude), (5, AWAY.latitude)]
    # The next connection repeats the actual value, which is now a change.
    store(database, repository, radio, 30, HOME)
    assert position_as_of(database, radio, 31) == (HOME.latitude, at(30))


@RADIOS
def test_first_surviving_repeat_is_restored_when_an_earlier_receipt_is_missing(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    for minutes in (0, 10, 20, 30):
        store(database, repository, radio, minutes, HOME)
    with database.session() as session:
        session.execute(
            delete(IngestionReceiptRow).where(IngestionReceiptRow.receipt_id == "minute-10")
        )
    store(database, repository, radio, 5, AWAY)
    assert [minutes for minutes, _ in history(database)] == [0, 5, 20]
    # Nothing proves the value at minute 10 any more, so the change stays in effect.
    assert position_as_of(database, radio, 11) == (AWAY.latitude, at(5))
    assert position_as_of(database, radio, 31) == (HOME.latitude, at(20))


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("voltage", "voltage"),
        ("battery_level", "power_state"),
        ("external_power", "power_state"),
    ],
)
def test_saved_record_identity_changes_only_for_the_shared_power_state(
    database: Database, name: str, key: str
) -> None:
    repository = seed(database)
    data = replace(
        cached_node(0, HOME),
        packet_type="telemetry",
        position=None,
        telemetry=(TelemetryValue(name, 1.0, "1"),),
    )
    repository.append(delivery("saved", data))
    project(database)
    with database.session() as session:
        assert session.scalars(select(CachedReceiptRow.cache_key)).all() == [
            ingestion_identity("cached-snapshot", SOURCE, NETWORK, str(SENDER), "telemetry", key)
        ]
