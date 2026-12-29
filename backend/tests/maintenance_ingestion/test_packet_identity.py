"""The bounded same-packet lookup classifies exactly as a scan of the complete key does."""

import random
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any

import pytest
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion import PostgresIngestionRepository
from sqlalchemy import event, select, text

from backend.tests.evidence.support import assert_current
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import opaque

pytestmark = pytest.mark.integration
WINDOW, REPLAY = timedelta(minutes=10), timedelta(hours=24)
MIDNIGHT = NOW.replace(hour=0)
type Classified = dict[str, tuple[str, bool, bool, tuple[str, ...]]]


# The reference rules read every copy of the key each time, and share no code with storage.


@dataclass
class Copy:
    at: datetime
    id: str
    payload: dict[str, Any]
    packet: str
    stored: bool = False
    counts: bool = False
    replay: bool = False
    notes: list[str] = field(default_factory=list[str])


@dataclass
class Group:
    anchor: Copy
    copies: list[Copy]


def headers_differ(first: Copy, second: Copy) -> bool:
    return any(
        None not in (first.payload[name], second.payload[name])
        and first.payload[name] != second.payload[name]
        for name in ("port", "native_destination")
    )


def content(copy: Copy) -> tuple[str, str]:
    return copy.payload["fingerprint_kind"], copy.payload["fingerprint"]


def same(first: Copy, second: Copy) -> bool:
    return content(first) == content(second) and not headers_differ(first, second)


def different(first: Copy, second: Copy) -> bool:
    return headers_differ(first, second) or (
        content(first)[0] == content(second)[0] and content(first) != content(second)
    )


def counted(group: Group) -> list[Copy]:
    return [copy for copy in group.copies if copy.counts]


def classify(copies: list[Copy]) -> dict[str, datetime]:
    """Classify every copy again, and return the anchor time of each counted packet."""
    copies.sort(key=lambda copy: (copy.at, copy.id))
    stored = {copy.packet for copy in copies if copy.stored}
    groups: list[Group] = []
    others: list[Copy] = []
    for copy in copies:
        copy.notes, copy.replay = list(copy.payload["notes"]), False
        copy.counts = copy.payload["ingest_class"] in {"live", "delayed"}
        if not copy.counts:
            others.append(copy)
            continue
        if groups and copy.at - groups[-1].anchor.at <= WINDOW:
            if any(different(member, copy) for member in counted(groups[-1])):
                copy.notes.append("suspected_collision")
            groups[-1].copies.append(copy)
            continue
        recent = [group for group in reversed(groups) if copy.at - group.anchor.at <= REPLAY]
        repeated = [group for group in recent if any(same(item, copy) for item in counted(group))]
        if repeated:
            copy.counts, copy.replay = False, True
            copy.notes.append("possible_replay")
            repeated[0].copies.append(copy)
            continue
        if any(different(member, copy) for group in recent for member in counted(group)):
            copy.notes.append("packet_id_reused")
        groups.append(Group(copy, [copy]))
    for copy in others:
        for group in groups:
            distance = abs(copy.at - group.anchor.at)
            if distance <= WINDOW or (
                distance <= REPLAY and any(same(item, copy) for item in counted(group))
            ):
                group.copies.append(copy)
                break
        else:
            groups.append(Group(copy, [copy]))
    used: set[str] = set()
    for group in groups:
        free = sorted(
            {copy.packet for copy in group.copies} - used, key=lambda id: (id not in stored, id)
        )
        chosen, split = free[0] if free else packet_name(group.anchor.id), 0
        while chosen in used:
            split += 1
            chosen = ingestion_identity("packet", group.anchor.id, "split", str(split))
        used.add(chosen)
        for copy in group.copies:
            copy.packet, copy.stored = chosen, True
    return {group.anchor.packet: group.anchor.at for group in groups if counted(group)}


def packet_name(receipt_id: str) -> str:
    return ingestion_identity("packet", receipt_id)


def classified(database: Database, packet_id: int = 42) -> Classified:
    with database.session() as session:
        rows = session.scalars(
            select(ObservationHistoryRow).where(ObservationHistoryRow.packet_id == packet_id)
        )
        return {
            row.receipt_id: (
                row.logical_id,
                row.counts_as_traffic,
                row.possible_replay,
                tuple(row.notes),
            )
            for row in rows
        }


def assert_parity(
    database: Database, repository: PostgresIngestionRepository, items: list[IngestionDelivery]
) -> None:
    """Project one key in this order, and compare every stored result after each arrival."""
    copies: list[Copy] = []
    packet_id = items[0].observation.packet_id
    for item in items:
        id = str(apply(database, repository, item)["receipt_id"])
        payload = encode_observation(item.observation)
        if payload["ingest_class"] == "live":
            payload["ingest_class"] = "delayed"
        copies.append(Copy(item.observation.received_at, id, payload, packet_name(id)))
        anchors = classify(copies)
        assert classified(database, packet_id) == {
            copy.id: (copy.packet, copy.counts, copy.replay, tuple(copy.notes)) for copy in copies
        }, item.receipt_id
        with database.session() as session:
            # Every stored packet still has a copy, so a replaced ID leaves nothing behind.
            assert set(session.scalars(select(LogicalPacketRow.id))) == set(
                session.scalars(select(ObservationHistoryRow.logical_id))
            )
            keys = {row.id: row.first_received_at for row in session.scalars(select(PacketKeyRow))}
        assert anchors.items() <= keys.items()


def copy_at(
    name: str, at: datetime, kind: str = "a", ingest_class: str = "live"
) -> IngestionDelivery:
    """Make one copy of the key. Kind "o" is opaque, and other kinds are content digests."""
    data = opaque(at) if kind == "o" else replace(observation(at), fingerprint=kind * 64)
    return delivery(name, replace(data, ingest_class=ingest_class), delayed=True)


def test_every_arrival_order_across_midnight_matches_a_complete_scan(database: Database) -> None:
    repository = seed(database)
    copies = [
        copy_at("anchor", MIDNIGHT - timedelta(minutes=5)),
        copy_at("opaque", MIDNIGHT + timedelta(minutes=3), "o"),
        copy_at("outside", MIDNIGHT + timedelta(minutes=6), "o"),
        copy_at("retained", MIDNIGHT + timedelta(minutes=12), "a", "retained"),
    ]
    for packet_id, order in enumerate(permutations(copies), start=1):
        # Each order has its own key, so that one database serves all of them.
        items = [
            replace(
                item,
                receipt_id=f"{packet_id}-{item.receipt_id}",
                observation=replace(item.observation, packet_id=packet_id),
            )
            for item in order
        ]
        assert_parity(database, repository, items)
    assert_current(database)


@pytest.mark.parametrize("seed_value", range(8))
def test_random_arrivals_near_every_window_edge_match_a_complete_scan(
    database: Database, seed_value: int
) -> None:
    chooser = random.Random(seed_value)
    offsets = [
        timedelta(hours=hours, minutes=minutes, microseconds=instant)
        for hours in (0, 24, 48, 72)
        for minutes in (-10, 0, 10)
        for instant in (0, 1)
    ]
    items: list[IngestionDelivery] = []
    for index, offset in enumerate(chooser.sample(offsets, 14)):
        ingest_class = chooser.choice(("live", "live", "live", "retained"))
        at = MIDNIGHT - timedelta(days=2) + offset
        items.append(copy_at(f"copy-{index}", at, chooser.choice("aabo"), ingest_class))
    assert_parity(database, seed(database), items)
    assert_current(database)


def test_long_lived_key_keeps_old_results_and_its_arrival_order(database: Database) -> None:
    times = [NOW - timedelta(hours=17 * index) for index in range(12)]
    items = [copy_at(f"copy-{index}", at, "ab"[index % 3 == 0]) for index, at in enumerate(times)]
    # The newest arrive first, so each older one can move everything after it.
    late = copy_at("late", times[6] + timedelta(minutes=3), "b")
    assert_parity(database, seed(database), [*items, late])
    assert_current(database)


def test_busy_key_projects_new_copies_and_refuses_an_unbounded_late_one(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    monkeypatch.setattr(ingestion, "MAX_IDENTITY_RECORDS", 6)
    # A complete scan would refuse the seventh copy, although only four can matter.
    for index in range(12):
        item = copy_at(f"copy-{index}", NOW - timedelta(hours=20 * (12 - index)))
        assert apply(database, repository, item)["status"] == "projected"
    before = classified(database)
    # Every later copy is within one replay window of the next, so all of them could move.
    first = apply(database, repository, copy_at("first", NOW - timedelta(hours=250), "b"))
    assert (first["status"], first["reason"]) == ("dropped", "identity_record_budget")
    assert classified(database) == before


def test_same_key_lookup_reads_only_the_partitions_in_its_window(database: Database) -> None:
    repository = seed(database)
    days = [NOW - timedelta(days=offset) for offset in range(8)]
    for index, at in enumerate(days):
        apply(database, repository, copy_at(f"day-{index}", at))
    payload = encode_observation(observation())
    with database.session() as session:
        # Other packets make the same-key index worth more than the receive-time index.
        session.add_all(
            ObservationHistoryRow(
                received_at=NOW + timedelta(seconds=index),
                receipt_id=f"other-{index}",
                network_id="fictional-network",
                source_id="fictional-source",
                native_sender=0x12345678,
                packet_id=1000 + index,
                logical_id=f"other-{index}",
                counts_as_traffic=True,
                possible_replay=False,
                notes=[],
                payload=payload,
            )
            for index in range(500)
        )
        session.flush()
        session.execute(text("ANALYZE observation_history"))
    lookups: list[tuple[str, Any]] = []

    def record(*values: Any) -> None:
        statement, parameters = values[2], values[3]
        if statement.startswith("SELECT") and "observation_history.packet_id = " in statement:
            lookups.append((statement, parameters))

    event.listen(database.engine, "before_cursor_execute", record)
    try:
        apply(database, repository, copy_at("newest", NOW + timedelta(minutes=1)))
    finally:
        event.remove(database.engine, "before_cursor_execute", record)
    assert len(lookups) == 1
    statement, parameters = lookups[0]
    assert "observation_history.received_at >= " in statement
    assert "observation_history.received_at <= " in statement and "LIMIT" in statement
    with database.session() as session:
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = session.connection().exec_driver_sql("EXPLAIN " + statement, parameters)
        steps = [str(step) for step in plan.scalars()]
    explained = "\n".join(steps)
    assert any(
        "Index Cond" in step and "packet_id" in step and "received_at" in step for step in steps
    ), steps
    read = [f"observation_history_{day:%Y%m%d}" in explained for day in days]
    # Three replay windows and 20 minutes reach the copy from three days earlier.
    assert read == [True] * 4 + [False] * 4, steps
