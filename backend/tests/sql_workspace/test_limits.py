"""Workspace limits: complete totals or a typed failure, and pages without gaps."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.observations import FixtureBatch, Node, Protocol
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    LINK_LIMIT,
    NODE_LIMIT,
    REFERENCE_TIME,
    InvalidWorkspaceFilter,
    Traffic,
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import NodeBudget, SampleFold, timeline_edges
from bunnyui.storage import workspace as workspace_storage
from bunnyui.storage import workspace_links, workspace_selection
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import EvidenceState, ReceptionFact
from bunnyui.storage.models import SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import NetworkRow
from bunnyui.storage.sql_workspace import workspace_session
from bunnyui.storage.workspace_details import matching_ids, read_traffic
from bunnyui.storage.workspace_links import LinkKey, link_groups
from bunnyui.storage.workspace_selection import EvidenceSelection, select_evidence
from bunnyui_fixture import fixture_batch
from sqlalchemy import event, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from backend.tests.sql_workspace.oracle import assert_parity
from backend.tests.sql_workspace.own_radio import OWN, OWN_SOURCE, mesh_with_own_radio, peer


def install(database: Database, *extra: Node) -> PostgresObservationRepository:
    batch = fixture_batch()
    return install_batch(database, replace(batch, nodes=(*batch.nodes, *extra)))


def install_batch(database: Database, batch: FixtureBatch) -> PostgresObservationRepository:
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(batch, "sql-limits")
    with Projector(database) as projector:
        assert projector.run_once() == 1
    return repository


# Failures


@pytest.mark.integration
def test_statement_timeout_is_a_typed_failure_without_totals(database: Database) -> None:
    repository = install(database)

    def shorten(connection: Connection) -> None:
        connection.exec_driver_sql("SET LOCAL statement_timeout = 200")

    with database.session() as holder:
        # A lock makes the read wait for longer than its limit on any machine.
        holder.execute(text(f"LOCK TABLE {ReceptionFact.__tablename__} IN ACCESS EXCLUSIVE MODE"))
        event.listen(database.engine, "begin", shorten)
        try:
            with pytest.raises(WorkspaceQueryTooLarge, match="time limit"):
                repository.read_workspace(WorkspaceQuery())
        finally:
            event.remove(database.engine, "begin", shorten)
    assert repository.read_workspace(WorkspaceQuery()).statistics.receptions == 6


@pytest.mark.integration
def test_other_database_errors_are_not_reported_as_an_oversized_query(database: Database) -> None:
    with pytest.raises(DBAPIError), workspace_session(database) as session:
        session.execute(text("SELECT 1 / 0"))


@pytest.mark.integration
def test_neighbor_stream_budget_fails_instead_of_returning_partial_samples(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = install(database)
    monkeypatch.setattr(workspace_links, "NEIGHBOR_SAMPLE_LIMIT", 1)
    with pytest.raises(WorkspaceQueryTooLarge, match="neighbor sample budget"):
        repository.read_workspace(WorkspaceQuery())
    # Other evidence needs no stream, so the budget does not apply to it.
    result = repository.read_workspace(WorkspaceQuery(WorkspaceFilters(evidence="traceroute")))
    assert result.statistics.link_samples == 1


@pytest.mark.integration
def test_incomplete_evidence_projection_is_never_read_as_an_empty_mesh(database: Database) -> None:
    repository = install(database)
    with database.session() as session:
        session.execute(update(EvidenceState).values(ready=False))
    with pytest.raises(RuntimeError, match="being rebuilt"):
        repository.read_workspace(WorkspaceQuery())


# Selectors


@pytest.mark.integration
def test_long_option_lists_are_marked_and_every_member_stays_selectable(
    database: Database,
) -> None:
    repository = install(database)
    before = repository.read_workspace(WorkspaceQuery()).options
    assert not before.sources_truncated and not before.networks_truncated
    with database.session() as session:
        for index in range(201):
            name = f"z-extra-{index:03d}"
            session.add(NetworkRow(id=name, name=name, protocol="meshtastic"))
            session.add(
                SourceProjection(
                    id=name, name=name, protocol="meshtastic", state="simulated", capabilities=[]
                )
            )
    options = repository.read_workspace(WorkspaceQuery()).options
    assert options.sources_truncated and options.networks_truncated
    assert len(options.sources) == len(options.networks) == 200
    # The last member is not listed, but it exists.
    last = "z-extra-200"
    for filters in (WorkspaceFilters(source=last), WorkspaceFilters(network=last)):
        result = repository.read_workspace(WorkspaceQuery(filters))
        assert result.statistics.nodes == result.bounds.total_traffic == 0
    selected = repository.read_workspace(WorkspaceQuery(WorkspaceFilters(source=last)))
    assert [row.id for row in selected.sources] == [last]


@pytest.mark.integration
@pytest.mark.parametrize("value", ["absent", "", "null\x00byte", "lone\ud800surrogate"])
def test_unknown_and_unstorable_identities_name_their_selector(
    database: Database, value: str
) -> None:
    repository = install(database)
    for field, filters in (
        ("network", WorkspaceFilters(network=value)),
        ("source", WorkspaceFilters(source=value)),
        ("node", WorkspaceFilters(node=value)),
    ):
        with pytest.raises(InvalidWorkspaceFilter) as error:
            repository.read_workspace(WorkspaceQuery(filters))
        assert error.value.field == field


@pytest.mark.integration
def test_search_folds_names_and_ids_like_python_and_treats_wildcards_as_text(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = {
        "knoten-ÄÖ": "Berg",
        "UPPER-id": "Straße 100%",
        "third-id": "GROẞE ÅKER",
    }
    extra = [
        Node(id, name, Protocol.MESHTASTIC, "fixture-meshtastic", "fixture-meshtastic-radio")
        for id, name in names.items()
    ]
    repository = install(database, *extra)

    def found(search: str) -> set[str]:
        result = repository.read_workspace(WorkspaceQuery(WorkspaceFilters(search=search)))
        return {row.id for row in result.nodes if not row.context_only}

    assert found("KNOTEN-äö") == {"knoten-ÄÖ"}
    assert found("upper-ID") == found("STRASSE") == found("100%") == {"UPPER-id"}
    assert found("grosse åker") == {"third-id"}
    assert found("fixture_base") == found("%%") == found("a\x00b") == set()
    monkeypatch.setattr(workspace_selection, "FOLDED_ID_LIMIT", 0)
    with pytest.raises(WorkspaceQueryTooLarge, match="identity budget"):
        found("äö")


# The person's own radios in a list that is cut


OWN_LINKS = (
    (OWN, peer(0), peer(0)),
    (OWN, peer(101), peer(101)),
    (peer(101), OWN, OWN),
)


def listed_own_links(workspace: Workspace) -> list[tuple[str, str]]:
    """Name the own links, after checking the order and the nodes of the whole answer."""
    keys = [
        (row.transmitter, row.receiver, row.reporter, row.source_id, row.evidence)
        for row in workspace.links
    ]
    ids = [row.id for row in workspace.nodes]
    assert keys == sorted(set(keys)) and ids == sorted(set(ids))
    assert {id for key in keys for id in key[:3]} <= set(ids)
    assert len(keys) <= LINK_LIMIT and len(ids) <= NODE_LIMIT
    return [key[:2] for key in keys if OWN in key[:2]]


@pytest.mark.integration
def test_own_links_stay_when_more_links_match_than_fit(database: Database) -> None:
    # Every radio hears all of the others: 102 times 101 links, before those of the own radio.
    install_batch(database, mesh_with_own_radio(102, 101, OWN_LINKS))
    result = assert_parity(database, WorkspaceQuery(), REFERENCE_TIME)
    assert listed_own_links(result) == [(peer(101), OWN), (OWN, peer(0)), (OWN, peer(101))]
    assert len(result.links) == LINK_LIMIT
    assert (result.bounds.total_nodes, result.bounds.total_links) == (103, 10_305)
    assert result.statistics.link_samples == 10_305
    assert result.bounds.links_truncated and not result.bounds.nodes_truncated


@pytest.mark.integration
@pytest.mark.parametrize(
    ("filters", "matching"),
    [
        pytest.param(WorkspaceFilters(), 5002, id="everything"),
        pytest.param(
            WorkspaceFilters(search="Synthetic Node"), 5001, id="search-without-the-own-radio"
        ),
    ],
)
def test_own_links_stay_when_more_radios_match_than_fit(
    database: Database, filters: WorkspaceFilters, matching: int
) -> None:
    own_links = (*OWN_LINKS, (OWN, peer(5000), peer(5000)))
    install_batch(database, mesh_with_own_radio(5001, 1, own_links))
    result = assert_parity(database, WorkspaceQuery(filters), REFERENCE_TIME)
    assert listed_own_links(result) == [
        (peer(101), OWN),
        (OWN, peer(0)),
        (OWN, peer(101)),
        (OWN, peer(5000)),
    ]
    own = next(row for row in result.nodes if row.id == OWN)
    assert own.own_source_id == OWN_SOURCE
    assert own.context_only == bool(filters.search)
    assert len(result.nodes) == NODE_LIMIT and result.statistics.nodes == matching
    assert (result.bounds.total_nodes, result.bounds.total_links) == (5002, 5005)
    assert result.bounds.nodes_truncated and result.bounds.links_truncated


@contextmanager
def recorded_statements(engine: Engine) -> Generator[list[str]]:
    statements: list[str] = []

    def record(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.mark.integration
def test_only_a_cut_answer_reads_the_own_links_by_themselves(
    database: Database, app_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = install_batch(database, mesh_with_own_radio(5, 1, ((OWN, peer(0), peer(0)),)))

    def link_reads(nodes: int, links: int) -> int:
        monkeypatch.setattr(workspace_storage, "NODE_LIMIT", nodes)
        monkeypatch.setattr(workspace_storage, "LINK_LIMIT", links)
        monkeypatch.setattr(workspace_links, "LINK_LIMIT", links)
        with recorded_statements(app_engine) as statements:
            repository.read_workspace(WorkspaceQuery())
        return sum("ranked_link" in statement for statement in statements)

    # Six radios and six links fit exactly.
    assert link_reads(6, 6) == 1
    assert link_reads(5, 6) == link_reads(6, 5) == 2


# Pages


@pytest.fixture
def reading(database: Database) -> Callable[[Session], EvidenceSelection]:
    install(database)
    return lambda session: select_evidence(
        session, WorkspaceQuery(range=DEFAULT_RANGE), fixture_mode=True
    )


@pytest.mark.integration
def test_pages_follow_each_other_without_gaps_or_repeats(
    database: Database, reading: Callable[[Session], EvidenceSelection]
) -> None:
    complete = PostgresObservationRepository(database).read_workspace(WorkspaceQuery())
    with workspace_session(database) as session:
        selection = reading(session)
        traffic: list[Traffic] = []
        while page := read_traffic(
            session,
            selection,
            2,
            before=(traffic[-1].received_at, traffic[-1].id) if traffic else None,
        ):
            assert len(page) <= 2
            traffic.extend(page)
        assert tuple(traffic) == complete.traffic

        nodes: list[str] = []
        while ids := matching_ids(session, selection, 1, after=nodes[-1] if nodes else None):
            nodes.extend(ids)
        assert nodes == [row.id for row in complete.nodes]

        everything = list(link_groups(session, selection))
        keys: list[LinkKey] = []
        while True:
            groups = link_groups(session, selection, after=keys[-1] if keys else None)
            first = next(groups, None)
            # Closing a partly read stream leaves the session usable.
            groups.close()
            if first is None:
                break
            keys.append(first.key)
        assert keys == [group.key for group in everything]
        assert len(keys) == complete.bounds.total_links


# Rules


def test_cached_value_horizon_starts_at_the_last_independent_sample() -> None:
    fold = SampleFold()
    start = DEFAULT_RANGE.since
    for hours in (0, 6, 12, 18):
        fold.add(start + timedelta(hours=hours), 5.5, 21600)
    assert (fold.count, fold.total) == (2, 11.0)
    fold.add(start + timedelta(hours=18, seconds=1), 6.0, 21600)
    fold.add(start + timedelta(hours=18, seconds=2), 5.5, 21600)
    assert fold.count == 4


def test_node_budget_admits_a_link_only_with_all_of_its_nodes() -> None:
    budget = NodeBudget(3, {"a"})
    assert not budget.admit(("b", "c", "c"))
    assert budget.admit(("a", "b", "b"))
    # The link touches the response, but only one of its two missing nodes fits.
    assert not budget.admit(("b", "c", "d"))
    assert budget.admit(("b", "c", "c")) and budget.included == {"a", "b", "c"}
    assert budget.admit(("a", "c", "b")) and not budget.admit(("a", "d", "d"))


def test_node_budget_fits_own_links_first_and_then_fills_the_rest() -> None:
    budget = NodeBudget(4)
    # Nothing is in the response yet, so an own link needs only room.
    assert budget.fit(("own", "z", "z")) and budget.included == {"own", "z"}
    assert not budget.fit(("own", "b", "c", "d"))
    budget.fill(("a", "own", "b", "c"))
    assert budget.included == {"own", "z", "a", "b"}
    assert budget.fit(("a", "z", "b")) and not budget.fit(("own", "c", "c"))


@pytest.mark.parametrize("microseconds,buckets", [(1, 1), (47, 47), (49, 48), (10**9, 48)])
def test_timeline_edges_are_ascending_and_cover_the_range(microseconds: int, buckets: int) -> None:
    since = DEFAULT_RANGE.since
    period = replace(DEFAULT_RANGE, until=since + timedelta(microseconds=microseconds))
    edges = timeline_edges(period)
    assert (edges[0], edges[-1], len(edges)) == (since, period.until, buckets + 1)
    assert list(edges) == sorted(set(edges))
