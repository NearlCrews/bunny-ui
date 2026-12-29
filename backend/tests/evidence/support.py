"""Compare stored facts with a clean rebuild, with history, and with the range query."""

from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from bunnyui.domain.workspace import LinkRecord, TimeRange, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import EdgeEvidence, query_edge_evidence
from bunnyui.storage.evidence_rebuild import restart_evidence, resume_evidence
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import LogicalPacketRow, ObservationHistoryRow
from bunnyui.storage.ingestion import read_ingestion
from bunnyui.storage.models import Base
from sqlalchemy import select
from sqlalchemy.orm import Session

type Rows = dict[str, dict[str, Any]]
FACTS: tuple[type[Base], ...] = (PacketFact, ReceptionFact, LinkFact, TelemetryFact)


def stored(session: Session, model: type[Base]) -> Rows:
    table = Base.metadata.tables[model.__tablename__]
    return {
        row["id"]: {str(name): value for name, value in row.items()}
        for row in session.execute(select(table)).mappings()
    }


def all_facts(database: Database) -> dict[str, Rows]:
    with database.session() as session:
        return {model.__tablename__: stored(session, model) for model in FACTS}


def rebuild(database: Database, page_size: int = 2) -> None:
    with database.session() as session:
        restart_evidence(session)
    resume_evidence(database, page_size)


def assert_current(database: Database) -> dict[str, Rows]:
    """Check that no fact is an orphan and that a rebuild from nothing changes none of them."""
    facts = all_facts(database)
    with database.session() as session:
        copies = {
            row.receipt_id: row.logical_id
            for row in session.execute(
                select(ObservationHistoryRow.receipt_id, ObservationHistoryRow.logical_id)
            )
        }
        packets = set(session.scalars(select(LogicalPacketRow.id)))
    live = {
        name: {id: row for id, row in rows.items() if not row["fixture"]}
        for name, rows in facts.items()
    }
    assert {id: row["packet"] for id, row in live["reception_fact"].items()} == copies
    assert set(live["packet_fact"]) == set(copies.values()) <= packets
    assert {row["packet"] for row in live["link_fact"].values()} <= set(live["packet_fact"])
    for row in live["telemetry_fact"].values():
        assert copies[row["receipt_id"]] == row["packet"]
    rebuild(database)
    assert all_facts(database) == facts
    return facts


def comparable(links: Iterable[LinkRecord]) -> Rows:
    """Express derived links as facts, without the columns that a link record does not have."""
    result: Rows = {}
    for link in links:
        values = asdict(link)
        del values["delivery_source_ids"]
        values["delivery_pairs"] = [
            {"source": source, "connection": connection} for source, connection in link.deliveries
        ]
        result[link.id] = values
    return result


def read_facts(
    database: Database, period: TimeRange, *, fixture_mode: bool = False
) -> tuple[Rows, EdgeEvidence]:
    """Combine stored links and edge links in the way that a workspace query must."""
    with database.session("REPEATABLE READ") as session:
        edges = query_edge_evidence(session, period.since, period.until, fixture_mode)
        links = {
            id: row
            for id, row in stored(session, LinkFact).items()
            if period.since <= row["observed_at"] < period.until
            and row["packet"] not in edges.excluded_packets
            and (fixture_mode or not row["fixture"])
        }
    for row in edges.links:
        assert set(row) == set(Base.metadata.tables["link_fact"].columns.keys())
        assert row["id"] not in links
        links[row["id"]] = row
    return links, edges


def assert_range_parity(database: Database, period: TimeRange) -> EdgeEvidence:
    """Compare the combined links with the ones that the earlier query derives."""
    links, edges = read_facts(database, period)
    with database.session("REPEATABLE READ") as session:
        expected = comparable(read_ingestion(session, WorkspaceQuery(range=period)).links)
    extra = ("packet", "rssi_dbm", "protocol", "network_id", "fixture")
    actual = {
        id: {name: value for name, value in row.items() if name not in extra}
        for id, row in links.items()
    }
    assert actual == expected
    return edges


def downgrade(database: Database, revision: str) -> None:
    configuration = Config()
    configuration.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    with database.engine.begin() as connection:
        configuration.attributes["connection"] = connection
        command.downgrade(configuration, revision)
