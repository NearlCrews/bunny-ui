"""Exact workspace totals, counted by PostgreSQL over every selected record."""

from dataclasses import dataclass
from typing import Any

from bunnyui.domain.workspace import SENDER_LIMIT, TimelineBucket, TopSender
from bunnyui.domain.workspace_rules import timeline_edges
from bunnyui.storage.sql_workspace import code_point
from bunnyui.storage.workspace_selection import EvidenceSelection
from sqlalchemy import (
    ARRAY,
    ColumnElement,
    DateTime,
    Subquery,
    Text,
    column,
    func,
    literal,
    select,
    true,
    union,
)
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class TrafficTotals:
    timeline: tuple[TimelineBucket, ...]
    logical_packets: int
    receptions: int
    excluded_observations: int
    # Every packet with a selected observation, including those that do not count.
    traffic: int


@dataclass(frozen=True)
class NodeTotals:
    matching: int
    # Matching nodes, and every other node that a selected link refers to.
    needed: int


def packet_groups(selection: EvidenceSelection) -> Subquery:
    """Group selected receptions by packet, in the terms that totals and lists share."""
    rows = selection.receptions
    counted = rows.c.counts_as_traffic
    return (
        select(
            rows.c.packet,
            func.count().label("observations"),
            func.count().filter(counted).label("receptions"),
            func.min(rows.c.received_at).filter(counted).label("first_counted_at"),
            # The latest counted reception dates a packet, if it has one.
            func.coalesce(
                func.max(rows.c.received_at).filter(counted), func.max(rows.c.received_at)
            ).label("latest_at"),
        )
        .group_by(rows.c.packet)
        .subquery("packet_group")
    )


def traffic_totals(session: Session, selection: EvidenceSelection) -> TrafficTotals:
    edges = timeline_edges(selection.query.range)
    starts = literal(list(edges[:-1]), ARRAY(DateTime(timezone=True)))

    def bucket(at: ColumnElement[Any]) -> ColumnElement[Any]:
        # The number of bucket starts at or before a time, or null without a time.
        return func.width_bucket(at, starts).label("bucket")

    rows = selection.receptions
    placed = select(bucket(rows.c.received_at), rows.c.counts_as_traffic.label("counted")).subquery(
        "placed_reception"
    )
    received = {
        row.bucket: (row.receptions, row.excluded)
        for row in session.execute(
            select(
                placed.c.bucket,
                func.count().filter(placed.c.counted).label("receptions"),
                func.count().filter(~placed.c.counted).label("excluded"),
            ).group_by(placed.c.bucket)
        )
    }
    groups = packet_groups(selection)
    first = select(bucket(groups.c.first_counted_at)).subquery("placed_packet")
    packets: dict[int | None, int] = {
        row.bucket: row.packets
        for row in session.execute(
            select(first.c.bucket, func.count().label("packets")).group_by(first.c.bucket)
        )
    }
    timeline = tuple(
        TimelineBucket(
            edges[index - 1],
            edges[index],
            packets.get(index, 0),
            *received.get(index, (0, 0)),
        )
        for index in range(1, len(edges))
    )
    return TrafficTotals(
        timeline,
        sum(row.logical_packets for row in timeline),
        sum(row.receptions for row in timeline),
        sum(row.excluded_observations for row in timeline),
        sum(packets.values()),
    )


def top_senders(session: Session, selection: EvidenceSelection) -> tuple[TopSender, ...]:
    """Name the radios with the most counted packets. Copies of one packet count once."""
    rows = selection.receptions
    packets = func.count(rows.c.packet.distinct())
    return tuple(
        TopSender(row.sender, row.packets)
        for row in session.execute(
            select(rows.c.sender, packets.label("packets"))
            .where(rows.c.counts_as_traffic, rows.c.sender != "")
            .group_by(rows.c.sender)
            .order_by(packets.desc(), code_point(rows.c.sender))
            .limit(SENDER_LIMIT)
        )
    )


def node_totals(session: Session, selection: EvidenceSelection) -> NodeTotals:
    matching = _count(session, selection.nodes.subquery("matching_node"))
    if not selection.selects_nodes:
        # Every endpoint of a selected link is a matching node.
        return NodeTotals(matching, matching)
    links = selection.links
    needed = union(
        selection.nodes,
        *(select(links.c[name]) for name in ("transmitter", "receiver", "reporter")),
    ).subquery("needed_node")
    return NodeTotals(matching, _count(session, needed))


def source_total(session: Session, selection: EvidenceSelection) -> int:
    """Count sources that delivered a selected reception, or a copy of a selected link."""
    filters, links = selection.query.filters, selection.links
    pair = (
        func.jsonb_to_recordset(links.c.delivery_pairs)
        .table_valued(column("source", Text), column("connection", Text))
        .render_derived(name="delivery_pair", with_types=True)
    )
    delivered = select(pair.c.source).select_from(links).join(pair, true())
    if filters.source is not None:
        delivered = delivered.where(pair.c.source == filters.source)
    if filters.connection is not None:
        delivered = delivered.where(pair.c.connection == filters.connection)
    sources = union(select(selection.receptions.c.source_id), delivered)
    return _count(session, sources.subquery("selected_source"))


def _count(session: Session, rows: Subquery) -> int:
    return session.scalar(select(func.count()).select_from(rows)) or 0
