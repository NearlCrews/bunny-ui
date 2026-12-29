"""The snapshot lists a bounded catalog, and still reports exact totals for all of it."""

from collections.abc import Iterable
from dataclasses import asdict
from typing import Any

import pytest
from bunnyui.domain.observations import Cursor, ListedNode, Snapshot, SnapshotBounds, utc_now
from bunnyui.domain.workspace import WorkspaceFilters, WorkspaceQuery
from bunnyui.storage import snapshot as snapshot_storage
from bunnyui.storage.database import Database
from bunnyui.storage.models import LinkProjection, NodeProjection, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow, SourceHealthRow
from bunnyui_fixture import fixture_batch
from pydantic import TypeAdapter
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.tests.history_api.support import expect_problem, install_fixture, open_harness

NETWORK = "fictional-network"
SENTINEL = b"fictional-sealed-credential"


def source(index: int, state: str = "connected") -> SourceProjection:
    name = f"source-{index:05d}"
    return SourceProjection(
        id=name, name=name, protocol="meshtastic", state=state, capabilities=["observe"]
    )


def node(index: int) -> NodeProjection:
    name = f"node-{index:05d}"
    return NodeProjection(
        id=name,
        name=name,
        protocol="meshtastic",
        network_id=NETWORK,
        source_id="source-00000",
        watched=False,
    )


def link(id: str, transmitter: int = 0, receiver: int = 1, reporter: int = 1) -> LinkProjection:
    return LinkProjection(
        id=id,
        transmitter=f"node-{transmitter:05d}",
        receiver=f"node-{receiver:05d}",
        reporter=f"node-{reporter:05d}",
        source_id="source-00000",
        evidence="reported_neighbor",
        snr_db=None,
        observed_at=utc_now(),
    )


def store(
    database: Database,
    sources: Iterable[SourceProjection],
    nodes: Iterable[NodeProjection] = (),
    links: Iterable[LinkProjection] = (),
) -> PostgresObservationRepository:
    with database.session() as session:
        for rows in (sources, nodes, links):
            session.add_all(rows)
            session.flush()
    return PostgresObservationRepository(database)


def bounds(snapshot: Snapshot) -> SnapshotBounds:
    assert snapshot.bounds is not None
    return snapshot.bounds


# Limits


@pytest.mark.integration
def test_default_limits_cut_lists_but_not_totals(database: Database) -> None:
    beyond = 5_000
    repository = store(
        database,
        (source(index) for index in range(5_003)),
        (node(index) for index in range(5_002)),
        [
            # These sort first, so a limit applied before the endpoint rule would list them.
            link("a-transmitter", transmitter=beyond),
            link("a-receiver", receiver=beyond),
            link("a-reporter", reporter=beyond + 1),
            *(link(f"link-{index:05d}") for index in range(5_001)),
        ],
    )
    snapshot = repository.read_snapshot()
    assert bounds(snapshot) == SnapshotBounds(
        5_000, 5_000, 5_000, 5_002, 5_003, 5_004, True, True, True
    )
    assert [row.id for row in snapshot.nodes] == [f"node-{index:05d}" for index in range(5_000)]
    assert [row.id for row in snapshot.sources] == [f"source-{index:05d}" for index in range(5_000)]
    assert [row.id for row in snapshot.links] == [f"link-{index:05d}" for index in range(5_000)]


@pytest.mark.integration
@pytest.mark.parametrize("role", ["transmitter", "receiver", "reporter"])
def test_link_with_one_unlisted_node_is_counted_but_not_listed(
    database: Database, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    repository = store(
        database,
        [source(0)],
        [node(index) for index in range(3)],
        [link("a-outside", **{role: 2}), link("inside")],
    )
    complete = repository.read_snapshot()
    assert {row.id for row in complete.links} == {"a-outside", "inside"}
    assert not bounds(complete).links_truncated

    monkeypatch.setattr(snapshot_storage, "NODE_LIMIT", 2)
    limited = repository.read_snapshot()
    assert [row.id for row in limited.links] == ["inside"]
    # The link limit has room for both links. The missing node alone makes the list partial.
    assert bounds(limited).total_links == 2 < bounds(limited).link_limit
    assert bounds(limited).links_truncated and bounds(limited).nodes_truncated
    assert not bounds(limited).sources_truncated


@pytest.mark.integration
def test_list_exactly_at_its_limit_is_complete(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(
        database, [source(0), source(1)], [node(0), node(1)], [link("first"), link("second")]
    )
    for name in ("NODE_LIMIT", "SOURCE_LIMIT", "LINK_LIMIT"):
        monkeypatch.setattr(snapshot_storage, name, 2)
    snapshot = repository.read_snapshot()
    assert (len(snapshot.nodes), len(snapshot.sources), len(snapshot.links)) == (2, 2, 2)
    assert bounds(snapshot) == SnapshotBounds(2, 2, 2, 2, 2, 2, False, False, False)


@pytest.mark.integration
def test_empty_catalog_is_complete(database: Database) -> None:
    snapshot = PostgresObservationRepository(database).read_snapshot()
    assert (snapshot.nodes, snapshot.sources, snapshot.links) == ((), (), ())
    assert bounds(snapshot) == SnapshotBounds(5_000, 5_000, 5_000, 0, 0, 0, False, False, False)


# Reads


@pytest.mark.integration
def test_configuration_and_health_are_read_only_for_listed_sources(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    app_engine: Engine,
) -> None:
    repository = store(database, [source(0), source(1)])
    with database.session() as session:
        session.add(NetworkRow(id=NETWORK, name=NETWORK, protocol="meshtastic"))
        session.flush()
        for index in range(2):
            name = f"source-{index:05d}"
            session.add(
                SourceConfigurationRow(
                    id=name,
                    network_id=NETWORK,
                    revision=1,
                    generation=1,
                    client_id=name,
                    settings={"enabled": index == 1},
                    secret_key_id="fictional-key",
                    secret_ciphertext=SENTINEL,
                )
            )
            session.add(
                SourceHealthRow(
                    id=name, generation=1, payload={"state": "connected"}, occurred_at=utc_now()
                )
            )
    monkeypatch.setattr(snapshot_storage, "SOURCE_LIMIT", 1)
    reads: list[tuple[str, str]] = []

    def record(*values: Any) -> None:
        reads.append((str(values[2]), str(values[3])))

    event.listen(app_engine, "before_cursor_execute", record)
    try:
        snapshot = repository.read_snapshot()
    finally:
        event.remove(app_engine, "before_cursor_execute", record)
    # The listed source is disabled, although its last projected state looks healthy.
    assert [(row.id, row.state) for row in snapshot.sources] == [("source-00000", "disabled")]
    assert bounds(snapshot).total_sources == 2 and bounds(snapshot).sources_truncated
    for table in ("source_configuration", "source_health_projection"):
        found = [read for read in reads if f"FROM {table}" in read[0]]
        assert len(found) == 1
        statement, parameters = found[0]
        assert f"WHERE {table}.id" in statement
        assert "source-00000" in parameters and "source-00001" not in parameters
    statements = " ".join(statement for statement, _ in reads)
    # Partition headroom names the history table in a catalog lookup, but reads no row of it.
    for unread in ("secret_ciphertext", "name_fold", "FROM observation_history", "logical_packet"):
        assert unread not in statements


@pytest.mark.integration
def test_totals_and_lists_belong_to_the_cursor_of_one_transaction(
    database: Database,
    app_engine: Engine,
) -> None:
    repository = store(database, [source(0)], [node(0)])
    before = repository.read_snapshot()
    additions: list[str] = []

    def add_after_cursor_read(*values: Any) -> None:
        if not additions and "FROM runtime_state" in str(values[2]):
            additions.append("node")
            store(database, [source(1)], [node(1)], [link("late")])

    event.listen(app_engine, "after_cursor_execute", add_after_cursor_read)
    try:
        captured = repository.read_snapshot()
    finally:
        event.remove(app_engine, "after_cursor_execute", add_after_cursor_read)
    assert additions == ["node"]
    assert (captured.nodes, captured.sources, captured.links, captured.bounds) == (
        before.nodes,
        before.sources,
        before.links,
        before.bounds,
    )
    current = bounds(repository.read_snapshot())
    assert (current.total_nodes, current.total_sources, current.total_links) == (2, 2, 1)


@pytest.mark.integration
def test_watch_of_an_unlisted_node_is_confirmed_by_a_workspace_point_read(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fixture(database)
    repository = PostgresObservationRepository(database)
    monkeypatch.setattr(snapshot_storage, "NODE_LIMIT", 1)
    target = "fixture-ridge"
    selections = (WorkspaceFilters(node=target), WorkspaceFilters(search="Ridge"))

    def watched(filters: WorkspaceFilters) -> tuple[str, bool]:
        result = repository.read_workspace(WorkspaceQuery(filters))
        return result.cursor, next(row.watched for row in result.nodes if row.id == target)

    before = repository.read_snapshot()
    assert target not in {row.id for row in before.nodes}
    repository.append_watch(target, True, "watch-unlisted")
    # Queued work changes neither the cursor nor the watched state.
    for filters in selections:
        assert watched(filters) == (before.cursor, False)
    with Projector(database) as projector:
        assert projector.run_once() == 1

    after = repository.read_snapshot()
    assert target not in {row.id for row in after.nodes}
    start, end = Cursor.parse(before.cursor), Cursor.parse(after.cursor)
    assert end == Cursor(start.epoch, start.sequence + 1)
    for filters in selections:
        assert watched(filters) == (after.cursor, True)


# Compatibility


@pytest.mark.integration
def test_fixture_catalog_keeps_its_complete_lists(database: Database) -> None:
    install_fixture(database)
    snapshot = PostgresObservationRepository(database).read_snapshot()
    batch = fixture_batch()
    assert snapshot.fixture
    assert snapshot.nodes == tuple(
        ListedNode(**asdict(row)) for row in sorted(batch.nodes, key=lambda row: row.id)
    )
    assert {row.id: row for row in snapshot.sources} == {row.id: row for row in batch.sources}
    assert snapshot.links == batch.links
    assert bounds(snapshot) == SnapshotBounds(5_000, 5_000, 5_000, 3, 3, 1, False, False, False)


@pytest.mark.integration
def test_api_reports_bounds_only_with_the_observation_permission(database: Database) -> None:
    install_fixture(database)
    with open_harness(database) as harness:
        denied = harness.get("/snapshot", harness.credential("messages:read"))
        expect_problem(denied, 403, "permission_denied")
        allowed = harness.get("/snapshot", harness.credential("observe:read"))
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["bounds"] == {
            "node_limit": 5_000,
            "source_limit": 5_000,
            "link_limit": 5_000,
            "total_nodes": 3,
            "total_sources": 3,
            "total_links": 1,
            "nodes_truncated": False,
            "sources_truncated": False,
            "links_truncated": False,
        }


def test_snapshots_without_bounds_stay_valid_and_unreported() -> None:
    now = utc_now()
    adapter = TypeAdapter(Snapshot)
    positional = Snapshot("fixture:1", now, True, (), (), (), False, 2, now, 1.5, 3, 7)
    stored = adapter.validate_python(
        {
            "cursor": "fixture:1",
            "occurred_at": now,
            "fixture": True,
            "nodes": [],
            "sources": [],
            "links": [],
        }
    )
    assert (positional.quarantined_work, positional.partition_days_ahead) == (3, 7)
    for value in (positional, stored):
        assert value.bounds is None
        assert adapter.validate_json(adapter.dump_json(value)) == value
