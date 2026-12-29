"""A rebuild or an upgrade gives the facts that ordinary projection gives."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.domain.ingestion import NodeClaim, TelemetryValue
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import LinkRecord, PacketRecord, ReceptionRecord, ReplayBatch
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_rebuild import (
    FIRST_STAGE,
    MAX_PAGE,
    advance_evidence,
    evidence_ready,
    rebuild_evidence,
    restart_evidence,
    resume_evidence,
)
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.migrations import migrate
from bunnyui.storage.replay import install_replay
from sqlalchemy import text

from backend.tests.evidence.support import all_facts, assert_current, downgrade
from backend.tests.meshcore.test_compatibility import schema_at
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

pytestmark = pytest.mark.integration
BEFORE = "20261224_10"
NETWORK, SOURCE = "fictional-network", "fictional-source"
SENDER = mesh_node_id(NETWORK, 0x12345678)
# SQL lower() keeps this letter, so only Python's rule gives the expected form.
NAME = "Stra\N{LATIN SMALL LETTER SHARP S}e"
type Rows = list[tuple[Any, ...]]


def populate(database: Database) -> PostgresIngestionRepository:
    """Store several live packets, a repeated copy, and one record of each fixture kind."""
    repository = seed(database)
    for index in range(4):
        data = replace(
            observation(NOW + timedelta(hours=index)),
            packet_id=100 + index,
            fingerprint=f"{index:064x}",
            telemetry=(TelemetryValue("voltage", 3.5 + index, "V"),),
        )
        apply(database, repository, delivery(f"live-{index}", data))
        later = replace(data, received_at=data.received_at + timedelta(seconds=9))
        apply(database, repository, delivery(f"copy-{index}", later))
    named = replace(
        observation(NOW + timedelta(hours=9)),
        packet_id=200,
        packet_type="nodeinfo",
        port=4,
        node_claim=NodeClaim(0x12345678, NAME),
    )
    apply(database, repository, delivery("named", named))
    packet = PacketRecord(
        "authored-packet", "meshtastic", NETWORK, SENDER, None, 7, "position", "Authored"
    )
    reception = ReceptionRecord(
        "authored-reception",
        packet.id,
        SOURCE,
        None,
        NOW,
        "serial",
        "live",
        "decoded",
        "unverified",
        False,
        None,
        -3,
        "local_reception",
        True,
    )
    link = LinkRecord(
        "authored-link", SENDER, SENDER, SENDER, SOURCE, "traceroute", None, NOW, "Authored", "tcp"
    )
    with database.session() as session:
        install_replay(session, ReplayBatch((packet,), (reception,), links=(link,)))
    return repository


def ready(database: Database) -> bool:
    with database.session() as session:
        return evidence_ready(session)


def state(database: Database) -> tuple[bool, str, str]:
    with database.session() as session:
        row = session.get(EvidenceState, 1)
        assert row is not None
        return row.ready, row.stage, row.cursor


def rows(database: Database, statement: str) -> Rows:
    with database.session() as session:
        return [tuple(row) for row in session.execute(text(statement))]


def test_interrupted_rebuild_continues_after_its_last_committed_page(database: Database) -> None:
    repository = populate(database)
    expected = all_facts(database)
    assert all(expected.values()) and ready(database)
    with database.session() as session:
        restart_evidence(session)
    assert not ready(database) and not any(all_facts(database).values())
    # Each fixture stage needs one page and one empty page. Two more pages reach live packets.
    for _ in range(8):
        with database.session() as session:
            assert advance_evidence(session, 1)
    committed, partial = state(database), all_facts(database)
    assert committed[1] == "packets" and committed[2]
    assert len(partial["packet_fact"]) == 3 < len(expected["packet_fact"])

    class Interruption(Exception):
        pass

    with pytest.raises(Interruption), database.session() as session:
        assert advance_evidence(session, 1)
        raise Interruption
    # The facts and the cursor of the interrupted page disappear together.
    assert (state(database), all_facts(database)) == (committed, partial)
    # New work can arrive on either side of the cursor before the rebuild continues.
    late = replace(observation(NOW - timedelta(minutes=2)), packet_id=100, fingerprint=f"{0:064x}")
    apply(database, repository, delivery("late", late, delayed=True))
    resume_evidence(database, 1)
    assert ready(database)
    facts = assert_current(database)
    assert len(facts["reception_fact"]) == len(expected["reception_fact"]) + 1


def test_changed_rules_make_facts_unready_until_the_next_migration(database: Database) -> None:
    populate(database)
    expected = all_facts(database)
    with database.session() as session:
        session.execute(text("UPDATE evidence_state SET version = :old"), {"old": 0})
        session.execute(text("UPDATE link_fact SET evidence = 'earlier rule'"))
        # Keep one row under an ID that no current rule gives, and lose the others.
        session.execute(
            text("DELETE FROM telemetry_fact WHERE id <> (SELECT min(id) FROM telemetry_fact)")
        )
        session.execute(text("UPDATE telemetry_fact SET id = 'earlier-rule'"))
    assert not ready(database)
    migrate(database)
    assert ready(database) and all_facts(database) == expected
    with database.session() as session:
        saved = session.get(EvidenceState, 1)
        assert saved is not None and saved.version == EVIDENCE_VERSION


def test_finished_rebuild_changes_nothing_when_it_is_repeated(database: Database) -> None:
    populate(database)
    before = rows(database, "SELECT id, xmin::text FROM packet_fact ORDER BY id")
    resume_evidence(database)
    with database.session() as session:
        rebuild_evidence(session)
        assert not advance_evidence(session)
    assert rows(database, "SELECT id, xmin::text FROM packet_fact ORDER BY id") == before


@pytest.mark.parametrize("size", [0, -1, MAX_PAGE + 1])
def test_page_size_is_bounded(database: Database, size: int) -> None:
    with database.session() as session, pytest.raises(ValueError, match="page size"):
        advance_evidence(session, size)


def test_upgrade_derives_the_same_facts_and_names_without_changing_records(
    database: Database,
) -> None:
    populate(database)
    names = "SELECT id, name, name_fold FROM node_projection ORDER BY id"
    records = (
        "SELECT receipt_id, logical_id, payload::text FROM observation_history ORDER BY receipt_id",
        "SELECT id, payload::text FROM logical_packet ORDER BY id",
        "SELECT id, payload::text FROM replay_reception ORDER BY id",
    )
    facts, folded = all_facts(database), rows(database, names)
    saved = [rows(database, statement) for statement in records]
    assert (SENDER, NAME, "strasse") in folded
    downgrade(database, BEFORE)
    assert rows(database, "SELECT to_regclass('packet_fact'), to_regclass('evidence_state')") == [
        (None, None)
    ]
    assert rows(
        database,
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = current_schema()"
        " AND table_name = 'node_projection' AND column_name = 'name_fold'",
    ) == [(0,)]
    migrate(database)
    assert ready(database) and all_facts(database) == facts
    assert rows(database, names) == folded
    assert [rows(database, statement) for statement in records] == saved


def test_earlier_target_never_needs_evidence_tables(database: Database) -> None:
    with schema_at(database, BEFORE) as earlier:
        assert rows(earlier, "SELECT to_regclass('evidence_state')") == [(None,)]
        migrate(earlier)
        assert ready(earlier) and not any(all_facts(earlier).values())


def test_restart_begins_with_the_first_stage(database: Database) -> None:
    with database.session() as session:
        restart_evidence(session)
    assert state(database) == (False, FIRST_STAGE, "")
