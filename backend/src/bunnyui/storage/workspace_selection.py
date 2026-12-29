"""Workspace selectors as SQL: their valid values, and the evidence that they select.

Every total and every detail list reads the same selected rows, so a response cannot
count one set of records and show another.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bunnyui.domain.identity_views import LinkedIdentityScope
from bunnyui.domain.workspace import (
    EVIDENCE_TYPES,
    SourceOption,
    WorkspaceFilters,
    WorkspaceOptions,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.storage.evidence_projection import EdgeEvidence, query_edge_evidence
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact
from bunnyui.storage.identity_links import linked_scope
from bunnyui.storage.models import NodeProjection, SourceProjection
from bunnyui.storage.source_state import LISTED
from bunnyui.storage.source_tables import NetworkRow, NodeIdentityRow
from bunnyui.storage.sql_workspace import among, code_point, storable, stream
from sqlalchemy import (
    ARRAY,
    Boolean,
    ColumnElement,
    Select,
    String,
    Subquery,
    all_,
    and_,
    case,
    column,
    false,
    func,
    literal,
    or_,
    select,
    true,
    union,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.orm import InstrumentedAttribute, Session

OPTION_LIMIT = 200
FOLDED_ID_LIMIT = 50_000
LINK_FIELDS = (
    "id",
    "packet",
    "observed_at",
    "transmitter",
    "receiver",
    "reporter",
    "source_id",
    "evidence",
    "snr_db",
    "provenance",
    "connection",
    "report_interval_seconds",
    "delivery_pairs",
)


@dataclass(frozen=True)
class EvidenceSelection:
    """The rows that one query selects, before any output limit.

    Each part can be read many times, and every read uses the caller's snapshot.
    """

    query: WorkspaceQuery
    fixture_mode: bool
    # Selected receptions, with their packet's sender and destination.
    receptions: Subquery
    # Selected links between known nodes of one protocol and network.
    links: Subquery
    # IDs of the matching nodes. Link endpoints outside this set are context.
    nodes: Select[str]
    # Whether a selector describes nodes themselves, so that context nodes can exist.
    selects_nodes: bool
    linked_identity: LinkedIdentityScope | None = None


def read_options(
    session: Session, connections: Sequence[str], selected: WorkspaceFilters | None = None
) -> WorkspaceOptions:
    """List selector values. A long source or network list is cut and marked."""
    protocols = session.scalars(select(NodeProjection.protocol).distinct())
    known = union(
        select(NodeProjection.network_id.label("id")), select(NetworkRow.id.label("id"))
    ).subquery("known_network")
    ordered = select(known.c.id).order_by(code_point(known.c.id))
    networks = list(session.scalars(ordered.limit(OPTION_LIMIT + 1)))
    sources = [
        SourceOption(row.id, row.name)
        for row in session.execute(
            select(SourceProjection.id, SourceProjection.name)
            .where(LISTED)
            .order_by(SourceProjection.id)
            .limit(OPTION_LIMIT + 1)
        )
    ]
    sources_truncated, networks_truncated = (
        len(sources) > OPTION_LIMIT,
        len(networks) > OPTION_LIMIT,
    )
    sources, networks = sources[:OPTION_LIMIT], networks[:OPTION_LIMIT]
    if selected is not None:
        if selected.network is not None and selected.network not in networks:
            networks.append(selected.network)
        if selected.source is not None and selected.source not in {row.id for row in sources}:
            row = session.get(SourceProjection, selected.source)
            if row is not None:
                sources.append(SourceOption(row.id, row.name))
    return WorkspaceOptions(
        tuple(sorted(protocols)),
        tuple(networks),
        tuple(sources),
        tuple(connections),
        EVIDENCE_TYPES,
        sources_truncated,
        networks_truncated,
    )


def validate_filters(session: Session, filters: WorkspaceFilters) -> None:
    """Reject unknown identities with point lookups, including those that no list shows."""
    filters.validate_catalog(
        networks=_existing(session, filters.network, NetworkRow.id, NodeProjection.network_id),
        sources=_existing(session, filters.source, SourceProjection.id),
        nodes=_existing(session, filters.node, NodeProjection.id),
    )


def _existing(
    session: Session, value: str | None, *columns: InstrumentedAttribute[str]
) -> frozenset[str]:
    if value is None or not storable(value):
        return frozenset()
    found = any(
        session.scalar(select(item).where(item == value).limit(1)) is not None for item in columns
    )
    return frozenset((value,)) if found else frozenset()


def select_evidence(
    session: Session, query: WorkspaceQuery, *, fixture_mode: bool
) -> EvidenceSelection:
    """Describe the selected rows. Only links at the range's edges are read here."""
    filters, period = query.filters, query.range
    edge = query_edge_evidence(session, period.since, period.until, fixture_mode)
    receptions = _eligible_receptions(query, fixture_mode)
    links = _eligible_links(query, fixture_mode, edge)
    scope = linked_scope(session, filters.node)
    rules = _node_rules(session, filters, scope)
    nodes = select(NodeProjection.id).where(*rules)
    if any(value is not None for value in (filters.source, filters.connection, filters.evidence)):
        nodes = nodes.where(
            NodeProjection.id.in_(
                union(
                    _endpoints(receptions, "sender", "destination", "receiver"),
                    _endpoints(links, "transmitter", "receiver", "reporter"),
                )
            )
        )
    # An eligible record associates its own endpoints with the source, connection, and
    # evidence selectors. Here only the selectors about nodes themselves are left to apply.
    catalog = select(
        NodeProjection.id,
        NodeProjection.protocol,
        NodeProjection.network_id,
        and_(true(), *rules).label("matched"),
    )
    return EvidenceSelection(
        query,
        fixture_mode,
        _selected_receptions(receptions, catalog, filters) if rules else receptions,
        _selected_links(links, catalog, filters),
        nodes,
        bool(rules),
        scope,
    )


def in_fixture_mode(
    fixture: InstrumentedAttribute[bool], fixture_mode: bool
) -> tuple[ColumnElement[bool], ...]:
    """Leave authored records out of a workspace that shows configured sources."""
    return () if fixture_mode else (fixture.is_(False),)


def _node_rules(
    session: Session, filters: WorkspaceFilters, scope: LinkedIdentityScope | None = None
) -> list[ColumnElement[bool]]:
    rules: list[ColumnElement[bool]] = []
    if filters.protocol is not None:
        rules.append(NodeProjection.protocol == filters.protocol)
    if filters.network is not None:
        rules.append(NodeProjection.network_id == filters.network)
    if filters.node is not None:
        rules.append(among(NodeProjection.id, scope.members if scope else (filters.node,)))
    if filters.watched is not None:
        rules.append(NodeProjection.watched.is_(filters.watched))
    if filters.search:
        rules.append(_search_rule(session, filters.search))
    return rules


def _search_rule(session: Session, search: str) -> ColumnElement[bool]:
    """Find literal text in names and IDs, with the domain's exact case folding.

    The ID of a Meshtastic radio that people see, such as !0a1b2c3d, is not its key here.

    Names are stored folded. PostgreSQL folds an ASCII ID in the same way as Python, and
    the few other IDs, which only authored records use, are folded here.
    """
    folded = search.casefold()
    if not storable(folded):
        return false()
    ascii_id = func.octet_length(NodeProjection.id) == func.char_length(NodeProjection.id)
    other: list[str] = []
    with stream(session, select(NodeProjection.id).where(~ascii_id)) as rows:
        for id in rows.scalars():
            if folded in id.casefold():
                other.append(id)
                if len(other) > FOLDED_ID_LIMIT:
                    raise WorkspaceQueryTooLarge("workspace search exceeds its identity budget")
    shown = func.concat("!", func.lpad(func.to_hex(NodeIdentityRow.native_id), 8, "0"))
    native = select(NodeIdentityRow.id).where(
        NodeIdentityRow.native_id.is_not(None), func.strpos(shown, folded) > 0
    )
    return or_(
        func.strpos(NodeProjection.name_fold, folded) > 0,
        NodeProjection.id.in_(native),
        and_(ascii_id, func.strpos(func.lower(code_point(NodeProjection.id)), folded) > 0),
        among(NodeProjection.id, other),
    )


def _eligible_receptions(query: WorkspaceQuery, fixture_mode: bool) -> Subquery:
    filters, period = query.filters, query.range
    rules: list[ColumnElement[bool]] = [
        ReceptionFact.received_at >= period.since,
        ReceptionFact.received_at < period.until,
        *in_fixture_mode(ReceptionFact.fixture, fixture_mode),
    ]
    if filters.source is not None:
        rules.append(ReceptionFact.source_id == filters.source)
    if filters.connection is not None:
        rules.append(ReceptionFact.connection == filters.connection)
    if filters.evidence is not None:
        # An excluded copy is never evidence, even if an adapter labeled it as such.
        rules.append(ReceptionFact.evidence == filters.evidence)
        rules.append(ReceptionFact.counts_as_traffic.is_(True))
    return (
        select(
            ReceptionFact.id,
            ReceptionFact.packet,
            ReceptionFact.source_id,
            ReceptionFact.receiver,
            ReceptionFact.received_at,
            ReceptionFact.connection,
            ReceptionFact.ingest_class,
            ReceptionFact.decode_state,
            ReceptionFact.authenticity,
            ReceptionFact.via_mqtt,
            ReceptionFact.rssi_dbm,
            ReceptionFact.snr_db,
            ReceptionFact.evidence,
            ReceptionFact.counts_as_traffic,
            ReceptionFact.updates_sender_last_heard,
            PacketFact.protocol,
            PacketFact.network_id,
            PacketFact.sender,
            PacketFact.destination,
        )
        .select_from(ReceptionFact)
        .join(PacketFact, PacketFact.id == ReceptionFact.packet)
        .where(*rules)
        .subquery("eligible_reception")
    )


def _eligible_links(query: WorkspaceQuery, fixture_mode: bool, edge: EdgeEvidence) -> Subquery:
    filters, period = query.filters, query.range
    rules: list[ColumnElement[bool]] = [
        LinkFact.observed_at >= period.since,
        LinkFact.observed_at < period.until,
        *in_fixture_mode(LinkFact.fixture, fixture_mode),
    ]
    if edge.excluded_packets:
        # Stored links describe a packet's whole occurrence, not only its copies in range.
        excluded = literal(sorted(edge.excluded_packets), ARRAY(String))
        rules.append(or_(LinkFact.packet.is_(None), LinkFact.packet != all_(excluded)))
    table = LinkFact.__table__
    stored = select(*(table.c[name] for name in LINK_FIELDS)).where(*rules)
    links = (union_all(stored, _edge_links(edge)) if edge.links else stored).subquery("known_link")
    # A record without delivery pairs was delivered once, by its own source.
    pairs = case(
        (
            func.jsonb_array_length(links.c.delivery_pairs) == 0,
            func.jsonb_build_array(
                func.jsonb_build_object(
                    "source", links.c.source_id, "connection", links.c.connection
                ),
                type_=JSONB,
            ),
        ),
        else_=links.c.delivery_pairs,
    )
    required = {
        name: value
        for name, value in (("source", filters.source), ("connection", filters.connection))
        if value is not None
    }
    selected: list[ColumnElement[bool]] = []
    if required:
        # One pair must hold both values. Two deliveries cannot satisfy one each.
        contains = pairs.op("@>", is_comparison=True, return_type=Boolean())
        selected.append(contains(literal([required], JSONB)))
    if filters.evidence is not None:
        selected.append(links.c.evidence == filters.evidence)
    others = [links.c[name] for name in LINK_FIELDS if name != "delivery_pairs"]
    return select(*others, pairs.label("delivery_pairs")).where(*selected).subquery("eligible_link")


def _edge_links(edge: EdgeEvidence) -> Select[Any]:
    """Present the links derived at the range's edges as rows of the stored shape."""
    payload = [{name: _json_value(row[name]) for name in LINK_FIELDS} for row in edge.links]
    table = LinkFact.__table__
    rows = (
        func.jsonb_to_recordset(literal(payload, JSONB))
        .table_valued(*(column(name, table.c[name].type) for name in LINK_FIELDS))
        .render_derived(name="edge_link", with_types=True)
    )
    return select(*(rows.c[name] for name in LINK_FIELDS))


def _json_value(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _endpoints(rows: Subquery, *names: str) -> Select[Any]:
    return select(func.unnest(array([rows.c[name] for name in names])))


def _selected_receptions(
    rows: Subquery, catalog: Select[str, str, str, bool], filters: WorkspaceFilters
) -> Subquery:
    sender, destination, receiver = (
        catalog.subquery(name) for name in ("sender_node", "destination_node", "receiver_node")
    )
    matched = or_(sender.c.matched, destination.c.matched, receiver.c.matched)
    if filters.node is None and filters.watched is None and not filters.search:
        # Traffic between unknown nodes still counts, unless a selector asks for a node.
        matched = or_(
            matched,
            and_(sender.c.id.is_(None), destination.c.id.is_(None), receiver.c.id.is_(None)),
        )
    rules = [matched]
    if filters.protocol is not None:
        rules.append(rows.c.protocol == filters.protocol)
    if filters.network is not None:
        rules.append(rows.c.network_id == filters.network)
    return (
        select(*rows.c)
        .select_from(rows)
        .outerjoin(sender, sender.c.id == rows.c.sender)
        .outerjoin(destination, destination.c.id == rows.c.destination)
        .outerjoin(receiver, receiver.c.id == rows.c.receiver)
        .where(*rules)
        .subquery("selected_reception")
    )


def _selected_links(
    rows: Subquery, catalog: Select[str, str, str, bool], filters: WorkspaceFilters
) -> Subquery:
    transmitter, receiver, reporter = (
        catalog.subquery(name) for name in ("transmitter_node", "receiver_node", "reporter_node")
    )
    rules = [
        or_(transmitter.c.matched, receiver.c.matched, reporter.c.matched),
        transmitter.c.protocol == receiver.c.protocol,
        transmitter.c.network_id == receiver.c.network_id,
    ]
    if filters.protocol is not None:
        rules.append(transmitter.c.protocol == filters.protocol)
    if filters.network is not None:
        rules.append(transmitter.c.network_id == filters.network)
    return (
        select(*rows.c)
        .select_from(rows)
        .join(transmitter, transmitter.c.id == rows.c.transmitter)
        .join(receiver, receiver.c.id == rows.c.receiver)
        .join(reporter, reporter.c.id == rows.c.reporter)
        .where(*rules)
        .subquery("selected_link")
    )
