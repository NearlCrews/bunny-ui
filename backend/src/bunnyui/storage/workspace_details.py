"""Bounded detail rows for nodes, positions, and traffic, read after every exact total."""

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from typing import Any, cast

from bunnyui.domain.positions import (
    OverrideRemoval,
    SelectionReason,
    select_position,
    valid_position,
)
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.domain.workspace import (
    FRESHNESS_THRESHOLDS,
    POSITION_LIMIT,
    RECEPTION_LIMIT,
    Battery,
    HeardVia,
    PositionRecord,
    ProtocolName,
    Reception,
    TimeRange,
    Traffic,
    WorkspaceNode,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import freshness, heard_via, position
from bunnyui.storage import replay
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow, PositionCandidateRow
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.position_projection import (
    position_record,
    positions_as_of,
    recent_candidates,
    valid_location,
)
from bunnyui.storage.replay import ReplayPosition, decode_replay
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    PositionRemovalRow,
    SourceConfigurationRow,
)
from bunnyui.storage.sql_workspace import among, code_point, stream
from bunnyui.storage.workspace_selection import EvidenceSelection
from bunnyui.storage.workspace_statistics import packet_groups
from sqlalchemy import (
    ColumnElement,
    DateTime,
    RowMapping,
    and_,
    exists,
    func,
    literal,
    or_,
    select,
    tuple_,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Session

POSSIBLE_REPLAY = "possible_replay"

# Traffic


def read_traffic(
    session: Session,
    selection: EvidenceSelection,
    limit: int,
    *,
    before: tuple[datetime, str] | None = None,
) -> tuple[Traffic, ...]:
    """List packets, newest first, optionally older than a page's last time and ID."""
    groups = packet_groups(selection)
    order = (groups.c.latest_at, code_point(groups.c.packet))
    chosen = select(groups).order_by(*(item.desc() for item in order)).limit(limit)
    if before is not None:
        at, id = before
        chosen = chosen.where(
            tuple_(*order) < tuple_(literal(at, DateTime(timezone=True)), literal(id))
        )
    page = chosen.subquery("traffic_page")
    rows = session.execute(
        select(page, PacketFact)
        .select_from(page)
        .join(PacketFact, PacketFact.id == page.c.packet)
        .order_by(page.c.latest_at.desc(), code_point(page.c.packet).desc())
    ).all()
    copies = read_receptions(session, selection, [row.packet for row in rows])
    return tuple(
        Traffic(
            packet.id,
            cast(ProtocolName, packet.protocol),
            packet.network_id,
            packet.sender,
            packet.destination,
            packet.packet_id,
            packet.packet_type,
            row.latest_at,
            row.receptions > 0,
            row.receptions,
            row.observations,
            row.observations - row.receptions,
            copies[packet.id],
            row.observations > RECEPTION_LIMIT,
            packet.provenance,
        )
        for row in rows
        for packet in (cast(PacketFact, row.PacketFact),)
    )


def read_receptions(
    session: Session, selection: EvidenceSelection, packets: Collection[str]
) -> dict[str, tuple[Reception, ...]]:
    """List recent copies of each packet, with counted copies before excluded ones."""
    rows = selection.receptions
    ranked = (
        select(
            rows,
            func.row_number()
            .over(
                partition_by=rows.c.packet,
                order_by=[
                    rows.c.counts_as_traffic.desc(),
                    rows.c.received_at.desc(),
                    code_point(rows.c.id).desc(),
                ],
            )
            .label("place"),
        )
        .where(among(rows.c.packet, packets))
        .subquery("ranked_reception")
    )
    copies: defaultdict[str, list[Reception]] = defaultdict(list)
    for row in session.execute(
        select(ranked)
        .where(ranked.c.place <= RECEPTION_LIMIT)
        .order_by(ranked.c.packet, ranked.c.place)
    ).mappings():
        copies[row["packet"]].append(reception_view(row))
    return {packet: tuple(copies[packet]) for packet in packets}


def reception_view(row: RowMapping) -> Reception:
    """Keep bounded traffic previews and reception pages on one public metadata shape."""
    return Reception(
        row["id"],
        row["source_id"],
        row["receiver"],
        row["received_at"],
        row["connection"],
        row["ingest_class"],
        row["decode_state"],
        row["authenticity"],
        row["via_mqtt"],
        row["rssi_dbm"],
        row["snr_db"],
        row["evidence"],
        row["counts_as_traffic"],
    )


# Nodes


def matching_ids(
    session: Session, selection: EvidenceSelection, limit: int, *, after: str | None = None
) -> list[str]:
    """List matching nodes in ID order, optionally after the last ID of a page."""
    order = code_point(NodeProjection.id)
    page = selection.nodes.order_by(order).limit(limit)
    if after is not None:
        page = page.where(order > after)
    return list(session.scalars(page))


def read_nodes(
    session: Session, selection: EvidenceSelection, ids: Collection[str]
) -> tuple[WorkspaceNode, ...]:
    """Describe the chosen nodes, and mark those that no selector matched as context."""
    until = selection.query.range.until
    matching = set(session.scalars(selection.nodes.where(among(NodeProjection.id, ids))))
    heard = _last_heard(session, selection, ids)
    radios = connected_radios(session, selection.fixture_mode)
    identities = _identities(session, until, ids)
    positions = node_positions(session, selection.query.range, ids, selection.fixture_mode)
    rows = session.scalars(
        select(NodeProjection)
        .where(among(NodeProjection.id, ids))
        .order_by(code_point(NodeProjection.id))
    )
    return tuple(
        WorkspaceNode(
            row.id,
            row.name,
            cast(ProtocolName, row.protocol),
            row.network_id,
            row.source_id,
            row.watched,
            position(shown.effective, until) if shown.effective is not None else None,
            tuple(position(record, until) for record in shown.history),
            last.at,
            freshness(last.at, until, FRESHNESS_THRESHOLDS["node_seconds"]),
            row.id not in matching,
            position(shown.latest, until)
            if shown.latest is not None and shown.latest != shown.effective
            else None,
            shown.reason,
            radios.get(row.id),
            identity.native_id,
            last.via,
            last.snr_db,
            identity.battery,
        )
        for row in rows
        for shown in (positions[row.id],)
        for last in (heard.get(row.id, NEVER_HEARD),)
        for identity in (identities.get(row.id, NO_IDENTITY),)
    )


@dataclass(frozen=True)
class LastHeard:
    at: datetime | None = None
    via: HeardVia | None = None
    snr_db: float | None = None


@dataclass(frozen=True)
class NodeIdentity:
    native_id: str | None = None
    battery: Battery | None = None


NEVER_HEARD = LastHeard()
NO_IDENTITY = NodeIdentity()


def _last_heard(
    session: Session, selection: EvidenceSelection, ids: Collection[str]
) -> dict[str, LastHeard]:
    rows = selection.receptions
    direct = rows.c.evidence == "local_reception"
    radio = and_(rows.c.connection != "mqtt", rows.c.via_mqtt.is_(False))
    found = session.execute(
        select(
            rows.c.sender,
            func.max(rows.c.received_at).label("heard_at"),
            func.max(rows.c.received_at).filter(direct).label("direct_at"),
            func.max(rows.c.received_at).filter(radio).label("radio_at"),
            func.avg(rows.c.snr_db).filter(direct).label("snr_db"),
        )
        .where(
            rows.c.counts_as_traffic,
            rows.c.updates_sender_last_heard,
            among(rows.c.sender, ids),
        )
        .group_by(rows.c.sender)
    )
    heard: dict[str, LastHeard] = {}
    for row in found:
        via = heard_via(row.heard_at, row.direct_at, row.radio_at)
        heard[row.sender] = LastHeard(row.heard_at, via, row.snr_db if via == "direct" else None)
    return heard


def connected_radios(session: Session, fixture_mode: bool) -> dict[str, str]:
    """Name the node that each source is connected to, from its confirmed identity."""
    radios: dict[str, str] = {}
    if fixture_mode:
        # An authored source has no settings. Its radio is the one that received its packets.
        for row in session.execute(
            select(ReceptionFact.source_id, func.min(ReceptionFact.receiver).label("receiver"))
            .where(ReceptionFact.fixture, ReceptionFact.evidence == "local_reception")
            .group_by(ReceptionFact.source_id)
            .having(func.count(ReceptionFact.receiver.distinct()) == 1)
            .order_by(ReceptionFact.source_id)
        ):
            radios.setdefault(row.receiver, row.source_id)
    for source in session.scalars(
        select(SourceConfigurationRow)
        .where(SourceConfigurationRow.kind.in_(("direct", "meshcore")))
        .order_by(SourceConfigurationRow.id)
    ):
        direct = source.kind == "direct"
        expected = source.settings.get("expected_node_id" if direct else "expected_public_key")
        if expected is None:
            continue
        identity = str(expected).lower()
        node = (
            mesh_node_id(source.network_id, node_number(identity))
            if direct
            else meshcore_node_id(source.network_id, identity)
        )
        radios.setdefault(node, source.id)
    return radios


def _identities(session: Session, until: datetime, ids: Collection[str]) -> dict[str, NodeIdentity]:
    power = func.jsonb_path_query_array(
        NodeIdentityRow.metrics,
        sql_cast('$[*] ? (@.name == "battery_level" || @.name == "external_power")', JSONPATH),
        type_=JSONB,
    )
    rows = session.execute(
        select(
            NodeIdentityRow.id,
            NodeIdentityRow.native_id,
            NodeIdentityRow.native_key,
            power.label("power"),
        ).where(among(NodeIdentityRow.id, ids))
    )
    return {
        row.id: NodeIdentity(
            f"!{row.native_id:08x}" if row.native_id is not None else row.native_key,
            _battery(row.power, until),
        )
        for row in rows
    }


def _battery(reports: list[dict[str, Any]], until: datetime) -> Battery | None:
    """Read the newest power state that is older than the end of the range."""
    dated = [
        (datetime.fromisoformat(report["received_at"]), report)
        for report in reports
        if report.get("received_at")
    ]
    known = [entry for entry in dated if entry[0] < until]
    if not known:
        return None
    at, report = max(known, key=lambda entry: entry[0])
    if report["name"] == "external_power":
        return Battery(None, True, at)
    return Battery(float(report["value"]), False, at)


# Positions


@dataclass(frozen=True)
class NodePosition:
    effective: PositionRecord | None
    latest: PositionRecord | None
    reason: SelectionReason
    history: tuple[PositionRecord, ...]


def positioned_nodes(session: Session, selection: EvidenceSelection) -> int:
    """Count every matching node that has a position in effect at the range's end."""
    until = selection.query.range.until
    node = selection.nodes.subquery("matching_node")
    removed = exists().where(
        PositionRemovalRow.node_id == ReplayPosition.node,
        PositionRemovalRow.occurred_at < until,
        PositionRemovalRow.occurred_at >= _authored_at(),
    )
    located = [
        exists().where(
            PositionCandidateRow.node_id == node.c.id,
            PositionCandidateRow.fallback.is_(fallback),
            PositionCandidateRow.received_at < until,
        )
        for fallback in (False, True)
    ]
    located.append(
        exists().where(
            ReplayPosition.node == node.c.id, *_authored_before(until), _overridden(), ~removed
        )
    )
    if selection.fixture_mode:
        ingest_class = func.coalesce(ReplayPosition.payload["ingest_class"].as_string(), "live")
        located.append(
            exists().where(
                ReplayPosition.node == node.c.id,
                *_authored_before(until),
                ~_overridden(),
                ingest_class != POSSIBLE_REPLAY,
            )
        )
    return session.scalar(select(func.count()).select_from(node).where(or_(*located))) or 0


def node_positions(
    session: Session, period: TimeRange, ids: Collection[str], fixture_mode: bool
) -> dict[str, NodePosition]:
    """Select each node's position from its checkpoints and its authored records.

    A checkpoint already accounts for every earlier report in its series. The history in
    the response is read separately, so it never decides which position is in effect.
    """
    since, until = period.since, period.until
    seeds = _by_node(positions_as_of(session, until, 4 * len(ids), ids))
    recent = _by_node(recent_candidates(session, since, until, POSITION_LIMIT, ids))
    replays = _by_node(_possible_replays(session, since, until, ids))
    removals = _removals(session, until, ids)

    def settle(node: str, authored: list[PositionRecord]) -> NodePosition:
        choice = select_position(
            (*seeds[node], *authored), until=until, removals=removals.get(node, ())
        )
        reports = [
            record
            for record in (*recent[node], *replays[node], *authored)
            if since <= _received_at(record) < until and valid_position(record)
        ]
        reports.sort(key=lambda record: (_received_at(record), record.id), reverse=True)
        return NodePosition(
            choice.effective,
            choice.latest_automatic,
            choice.reason,
            tuple(reports[:POSITION_LIMIT]),
        )

    settled = {
        node: settle(node, authored)
        for node, authored in _authored(session, period, ids, fixture_mode)
    }
    return {node: settled.get(node) or settle(node, []) for node in ids}


def _by_node(records: Iterable[PositionRecord]) -> defaultdict[str, list[PositionRecord]]:
    grouped: defaultdict[str, list[PositionRecord]] = defaultdict(list)
    for record in records:
        grouped[record.node].append(record)
    return grouped


def _received_at(record: PositionRecord) -> datetime:
    return record.received_at or record.observed_at


def _removals(
    session: Session, until: datetime, ids: Collection[str]
) -> dict[str, tuple[OverrideRemoval, ...]]:
    """Read each node's last removal. It cancels everything that an earlier one did."""
    found = session.execute(
        select(PositionRemovalRow.node_id, func.max(PositionRemovalRow.occurred_at).label("at"))
        .where(among(PositionRemovalRow.node_id, ids), PositionRemovalRow.occurred_at < until)
        .group_by(PositionRemovalRow.node_id)
    )
    return {row.node_id: (OverrideRemoval("latest", row.node_id, row.at),) for row in found}


def _possible_replays(
    session: Session, since: datetime, until: datetime, ids: Collection[str]
) -> Iterator[PositionRecord]:
    """Read recent positions that history shows, although none of them can be selected.

    Only a packet with a known sender can be a replay, so its sender is the node. The
    rank keeps every report that ties for the last place, because ties break by an ID
    that is derived from the receipt.
    """
    report = ObservationHistoryRow.payload["position"]
    ranked = (
        select(
            ReceptionFact.id,
            ReceptionFact.received_at,
            func.rank()
            .over(partition_by=PacketFact.sender, order_by=ReceptionFact.received_at.desc())
            .label("place"),
        )
        .select_from(ReceptionFact)
        .join(PacketFact, PacketFact.id == ReceptionFact.packet)
        .join(
            ObservationHistoryRow,
            and_(
                ObservationHistoryRow.received_at == ReceptionFact.received_at,
                ObservationHistoryRow.receipt_id == ReceptionFact.id,
            ),
        )
        .where(
            ReceptionFact.received_at >= since,
            ReceptionFact.received_at < until,
            ReceptionFact.evidence == POSSIBLE_REPLAY,
            ReceptionFact.fixture.is_(False),
            among(PacketFact.sender, ids),
            valid_location(
                report["longitude"].as_float(),
                report["latitude"].as_float(),
                report["precision_bits"].as_integer(),
            ),
        )
        .subquery("ranked_replay")
    )
    statement = (
        select(ObservationHistoryRow)
        .join(
            ranked,
            and_(
                ObservationHistoryRow.received_at == ranked.c.received_at,
                ObservationHistoryRow.receipt_id == ranked.c.id,
            ),
        )
        .where(
            ranked.c.place <= POSITION_LIMIT,
            # The planner needs constant limits to skip partitions outside the range.
            ObservationHistoryRow.received_at >= since,
            ObservationHistoryRow.received_at < until,
        )
    )
    with stream(session, statement) as rows:
        for row in rows.scalars():
            record = position_record(row)
            if record is not None:
                yield record


def _authored(
    session: Session, period: TimeRange, ids: Collection[str], fixture_mode: bool
) -> Iterator[tuple[str, list[PositionRecord]]]:
    """Read operator overrides, and a fixture's own positions, one node at a time.

    Fixture positions have no checkpoints, so their complete history is folded. Of the
    overrides before the range, only a node's last one can still apply inside it.
    """
    since, until = period.since, period.until
    before = (among(ReplayPosition.node, ids), *_authored_before(until))
    ranked = (
        select(
            ReplayPosition.id,
            func.row_number()
            .over(
                partition_by=ReplayPosition.node,
                order_by=[_authored_at().desc(), code_point(ReplayPosition.id).desc()],
            )
            .label("place"),
        )
        .where(*before, _overridden(), _authored_at() < since)
        .subquery("prior_override")
    )
    needed = and_(
        _overridden(),
        or_(
            _authored_at() >= since,
            ReplayPosition.id.in_(select(ranked.c.id).where(ranked.c.place == 1)),
        ),
    )
    if fixture_mode:
        needed = or_(needed, ~_overridden())
    statement = (
        select(ReplayPosition.node, ReplayPosition.payload)
        .where(*before, needed)
        .order_by(ReplayPosition.node)
    )
    total = 0
    with stream(session, statement) as rows:
        for node, group in groupby(rows, key=lambda row: row.node):
            payloads = [row.payload for row in group]
            total += len(payloads)
            if total > replay.MAX_QUERY_RECORDS:
                raise WorkspaceQueryTooLarge("workspace positions exceed the record budget")
            yield node, list(decode_replay({"positions": payloads}).positions)


def _overridden() -> ColumnElement[bool]:
    return ReplayPosition.payload["origin"].as_string() == "operator_override"


def _authored_at() -> ColumnElement[datetime]:
    """Order authored records as the domain does, by receive time when one is known."""
    received_at = ReplayPosition.payload["received_at"].as_string()
    return func.coalesce(sql_cast(received_at, DateTime(timezone=True)), ReplayPosition.observed_at)


def _authored_before(until: datetime) -> tuple[ColumnElement[bool], ...]:
    """Match valid authored positions that a reader of this range can know about."""
    payload = ReplayPosition.payload
    return (
        ReplayPosition.observed_at < until,
        _authored_at() < until,
        valid_location(
            payload["longitude"].as_float(),
            payload["latitude"].as_float(),
            payload["precision_bits"].as_integer(),
            payload["precision_m"].as_float(),
        ),
    )
