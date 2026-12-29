"""Workspace limits: complete totals or a typed failure, and pages without gaps."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.observations import Node, Protocol
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    InvalidWorkspaceFilter,
    Traffic,
    WorkspaceFilters,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import NodeBudget, SampleFold, timeline_edges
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
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


def install(database: Database, *extra: Node) -> PostgresObservationRepository:
    batch = fixture_batch()
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(replace(batch, nodes=(*batch.nodes, *extra)), "sql-limits")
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


@pytest.mark.parametrize("microseconds,buckets", [(1, 1), (47, 47), (49, 48), (10**9, 48)])
def test_timeline_edges_are_ascending_and_cover_the_range(microseconds: int, buckets: int) -> None:
    since = DEFAULT_RANGE.since
    period = replace(DEFAULT_RANGE, until=since + timedelta(microseconds=microseconds))
    edges = timeline_edges(period)
    assert (edges[0], edges[-1], len(edges)) == (since, period.until, buckets + 1)
    assert list(edges) == sorted(set(edges))
