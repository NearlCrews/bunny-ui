"""Keep the evidence facts equal to the history and fixture records behind them.

The projector calls these functions in the transaction that changes a packet, so a reader
never sees facts for another classification. A query calls `query_edge_evidence` for the
packets whose copies its range separates, because their stored links describe every copy.

Under storage pressure, retention removes some reception and telemetry facts of settled
packets, whose copies can no longer change. History keeps those copies until their day is
retired, so a rebuild derives the removed facts again, with the same values.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from itertools import batched
from typing import Any

from bunnyui.domain.workspace import (
    LinkRecord,
    PacketRecord,
    ReceptionRecord,
    ReplayBatch,
    WorkspaceQueryTooLarge,
)
from bunnyui.storage.evidence import is_reportable, link_samples, reception, subject_node_id
from bunnyui.storage.evidence_tables import (
    REPORT_SPAN,
    LinkFact,
    PacketFact,
    ReceptionFact,
    TelemetryFact,
)
from bunnyui.storage.ingest_tables import (
    LogicalPacketRow,
    ObservationHistoryRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion_maintenance import mark_changed_times
from bunnyui.storage.models import Base, NodeProjection
from bunnyui.storage.query_budget import MAX_HISTORY_QUERY_JSON_BYTES, MAX_HISTORY_QUERY_RECORDS
from sqlalchemy import (
    ColumnElement,
    DateTime,
    RowMapping,
    Select,
    Text,
    and_,
    cast,
    delete,
    func,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, load_only

PACKET_PAGE = 200
WRITE_PAGE = 1000
CATALOG_PAGE = 1000
MAX_EDGE_PACKETS = 5_000
MAX_EDGE_RECORDS = MAX_HISTORY_QUERY_RECORDS
MAX_EDGE_JSON_BYTES = MAX_HISTORY_QUERY_JSON_BYTES
MAX_EDGE_LINKS = 50_000
EDGE_TOO_LARGE = "workspace range edge exceeds evidence budget"
UNKNOWN = "unknown"
type Values = dict[str, Any]
type Change = tuple[Values | None, Values | None]
type Fact = type[PacketFact] | type[ReceptionFact] | type[LinkFact] | type[TelemetryFact]
# The packet columns that summaries group by.
SUMMARY_COLUMNS = ("protocol", "network_id", "sender", "packet_type")

PACKET_COLUMNS = (
    PacketFact.id,
    PacketFact.protocol,
    PacketFact.network_id,
    PacketFact.sender,
    PacketFact.destination,
    PacketFact.packet_id,
    PacketFact.packet_type,
    PacketFact.provenance,
)


@dataclass(frozen=True)
class EdgeEvidence:
    """Links to use instead of the stored ones for packets that a range edge separates.

    A query leaves out every stored link of the excluded packets, and adds these links.
    Their keys are the columns of `LinkFact`.
    """

    excluded_packets: tuple[str, ...] = ()
    links: tuple[Values, ...] = ()


@dataclass
class _Facts:
    packets: list[Values] = field(default_factory=list[Values])
    receptions: list[Values] = field(default_factory=list[Values])
    links: list[Values] = field(default_factory=list[Values])
    telemetry: list[Values] = field(default_factory=list[Values])


def history_copies(*criteria: ColumnElement[bool]) -> Select[ObservationHistoryRow]:
    """Select stored copies by the columns that evidence rules use.

    Naming them keeps the backfill usable after a later revision maps another column.
    """
    row = ObservationHistoryRow
    return (
        select(row)
        .options(
            load_only(
                row.received_at,
                row.receipt_id,
                row.network_id,
                row.source_id,
                row.native_sender,
                row.native_key,
                row.packet_id,
                row.logical_id,
                row.counts_as_traffic,
                row.possible_replay,
                row.notes,
                row.payload,
                row.protocol,
            )
        )
        .where(*criteria)
    )


def sync_packet_evidence(
    session: Session,
    packet_ids: Iterable[str],
    obsolete: Iterable[str] = (),
    *,
    rows: Iterable[ObservationHistoryRow] | None = None,
    record_final_changes: bool = True,
) -> None:
    """Make the facts of these packets match their stored copies, and remove obsolete packets.

    A caller that already holds every copy of every named packet passes them as rows.
    Otherwise they are read again. Only facts that differ are written, so repeating the
    call changes nothing. A named packet without any stored copy loses its facts. The same
    transaction marks the summary of every hour and day that a difference can change.
    """
    session.flush()
    times: set[datetime] = set()
    current = set(packet_ids)
    held = _by_packet(rows) if rows is not None else None
    for page in batched(sorted(current | set(obsolete)), PACKET_PAGE, strict=False):
        wanted = [id for id in page if id in current]
        copies = (
            held
            if held is not None
            else _by_packet(
                session.scalars(history_copies(ObservationHistoryRow.logical_id.in_(wanted)))
            )
        )
        facts = _Facts()
        for packet in _stored_packets(session, wanted):
            _derive(facts, packet, copies.get(packet.id, []))
        packets = _replace(session, PacketFact, "id", page, facts.packets)
        receptions = _replace(session, ReceptionFact, "packet", page, facts.receptions)
        links = _replace(session, LinkFact, "packet", page, facts.links)
        telemetry = _replace(session, TelemetryFact, "packet", page, facts.telemetry)
        times |= _changed_times(facts, packets, receptions, links, telemetry)
    mark_changed_times(session, times, record_final_changes=record_final_changes)


def _changed_times(
    facts: _Facts,
    packets: list[Change],
    receptions: list[Change],
    links: list[Change],
    telemetry: list[Change],
) -> set[datetime]:
    """Name every old and new time at which a summary counted, or now counts, a changed fact.

    A packet's type, network, and sender group each of its receptions. The first counted
    report of a metric supplies its sample, so one changed report can move that sample to
    or from another report of the packet, on the other side of an hour.
    """
    regrouped = {
        row["id"]
        for before, after in packets
        for row in (before, after)
        if row is not None
        and (
            before is None
            or after is None
            or any(before[name] != after[name] for name in SUMMARY_COLUMNS)
        )
    }
    resampled = {
        row["packet"] for change in telemetry for row in change if row is not None and _live(row)
    }
    changed = [
        *(row for change in receptions for row in change if row is not None),
        *(row for row in facts.receptions if row["packet"] in regrouped),
        *(row for change in telemetry for row in change if row is not None),
        *(row for row in facts.telemetry if row["packet"] in resampled),
    ]
    return {row["received_at"] for row in changed if _live(row)} | {
        row["observed_at"]
        for change in links
        for row in change
        if row is not None and not row["fixture"]
    }


def _live(row: Values) -> bool:
    """Accept a fact that summaries count. Fixture evidence is never collected traffic."""
    return row["counts_as_traffic"] and not row["fixture"]


def install_fixture_evidence(session: Session, batch: ReplayBatch) -> None:
    """Store authored fixture records as facts, marked so that a live query omits them.

    A fixture record can replace an earlier fixture record, but never live evidence.
    """
    session.flush()
    _upsert(session, PacketFact, [_packet_values(row, fixture=True) for row in batch.packets])
    _upsert(
        session, ReceptionFact, [_reception_values(row, fixture=True) for row in batch.receptions]
    )
    catalog = _catalog(session, {row.transmitter for row in batch.links})
    links: list[Values] = []
    for row in batch.links:
        # A link without a known transmitter matches no node, so no query can return it.
        protocol, network_id = catalog.get(row.transmitter, (UNKNOWN, UNKNOWN))
        links.append(_link_values(row, None, None, protocol, network_id, fixture=True))
    _upsert(session, LinkFact, links)


def query_edge_evidence(
    session: Session, since: datetime, until: datetime, fixture_mode: bool
) -> EdgeEvidence:
    """Derive links again for each packet with reportable copies on both sides of an edge.

    Only copies received at or after `since` and before `until` support these links. The
    caller supplies one repeatable-read snapshot for this call and its other reads. Work
    beyond a budget raises an error, because a partial answer would be a wrong count.
    """
    packets = [
        PacketRecord(**_named(row))
        for row in session.execute(
            select(*PACKET_COLUMNS)
            .where(_separated(since, until, fixture_mode))
            .order_by(PacketFact.id)
            .limit(MAX_EDGE_PACKETS + 1)
        ).mappings()
    ]
    if len(packets) > MAX_EDGE_PACKETS:
        raise WorkspaceQueryTooLarge(EDGE_TOO_LARGE)
    pages = [
        and_(
            ObservationHistoryRow.received_at >= since,
            ObservationHistoryRow.received_at < until,
            ObservationHistoryRow.logical_id.in_([packet.id for packet in page]),
        )
        for page in batched(packets, PACKET_PAGE, strict=False)
    ]
    _require_edge_budget(session, pages)
    links: list[Values] = []
    for page, selected in zip(batched(packets, PACKET_PAGE, strict=False), pages, strict=True):
        copies = _by_packet(session.scalars(history_copies(selected)))
        for packet in page:
            links.extend(_packet_links(packet, _reports(copies.get(packet.id, []))))
        if len(links) > MAX_EDGE_LINKS:
            raise WorkspaceQueryTooLarge(EDGE_TOO_LARGE)
    return EdgeEvidence(tuple(packet.id for packet in packets), tuple(links))


def _separated(since: datetime, until: datetime, fixture_mode: bool) -> ColumnElement[bool]:
    # The span of a packet without reports would be unbounded, so the index omits it too.
    contains = literal_column(REPORT_SPAN).bool_op("@>")
    return and_(
        PacketFact.first_report_at.is_not(None),
        or_(*(contains(literal(edge, DateTime(timezone=True))) for edge in (since, until))),
        or_(literal(fixture_mode), PacketFact.fixture.is_(False)),
    )


def _require_edge_budget(session: Session, pages: Sequence[ColumnElement[bool]]) -> None:
    """Measure every selected copy in PostgreSQL before any payload is loaded."""
    records = size = 0
    for selected in pages:
        found, stored = session.execute(
            select(
                func.count(),
                func.coalesce(
                    func.sum(func.octet_length(cast(ObservationHistoryRow.payload, Text))), 0
                ),
            ).where(selected)
        ).one()
        records, size = records + found, size + int(stored)
        if records > MAX_EDGE_RECORDS or size > MAX_EDGE_JSON_BYTES:
            raise WorkspaceQueryTooLarge(EDGE_TOO_LARGE)


def _by_packet(rows: Iterable[ObservationHistoryRow]) -> dict[str, list[ObservationHistoryRow]]:
    """Group copies by packet, in receive order."""
    copies: dict[str, list[ObservationHistoryRow]] = defaultdict(list)
    for row in sorted(rows, key=lambda row: (row.received_at, row.receipt_id)):
        copies[row.logical_id].append(row)
    return copies


def _reports(rows: Iterable[ObservationHistoryRow]) -> list[ObservationHistoryRow]:
    return [row for row in rows if is_reportable(row)]


def _named(row: RowMapping) -> Values:
    return {str(name): value for name, value in row.items()}


def _stored_packets(session: Session, ids: Sequence[str]) -> list[PacketRecord]:
    payloads = session.scalars(select(LogicalPacketRow.payload).where(LogicalPacketRow.id.in_(ids)))
    return [PacketRecord(**payload["packet"]) for payload in payloads]


def _derive(facts: _Facts, packet: PacketRecord, copies: list[ObservationHistoryRow]) -> None:
    if not copies:
        return
    reports = _reports(copies)
    facts.packets.append(
        _packet_values(
            packet,
            fixture=False,
            first=reports[0].received_at if reports else None,
            last=reports[-1].received_at if reports else None,
        )
    )
    facts.receptions.extend(_reception_values(reception(row), fixture=False) for row in copies)
    facts.links.extend(_packet_links(packet, reports))
    for row in copies:
        facts.telemetry.extend(_telemetry_values(row))


def _packet_links(packet: PacketRecord, reports: list[ObservationHistoryRow]) -> list[Values]:
    return [
        _link_values(
            sample.record,
            sample.rssi_dbm,
            packet.id,
            packet.protocol,
            packet.network_id,
            fixture=False,
        )
        for sample in link_samples(packet, reports)
    ]


def _number(value: float | None) -> float | None:
    """Give a value the form that its column returns. JSONB can return an integer."""
    return None if value is None else float(value)


def _packet_values(
    record: PacketRecord,
    *,
    fixture: bool,
    first: datetime | None = None,
    last: datetime | None = None,
) -> Values:
    return {
        **asdict(record),
        "fixture": fixture,
        "first_report_at": first,
        "last_report_at": last,
    }


def _reception_values(record: ReceptionRecord, *, fixture: bool) -> Values:
    return {
        **asdict(record),
        "rssi_dbm": _number(record.rssi_dbm),
        "snr_db": _number(record.snr_db),
        "updates_sender_last_heard": record.updates_sender_last_heard,
        "fixture": fixture,
    }


def _link_values(
    record: LinkRecord,
    rssi_dbm: float | None,
    packet: str | None,
    protocol: str,
    network_id: str,
    *,
    fixture: bool,
) -> Values:
    return {
        "id": record.id,
        "packet": packet,
        "observed_at": record.observed_at,
        "transmitter": record.transmitter,
        "receiver": record.receiver,
        "reporter": record.reporter,
        "source_id": record.source_id,
        "evidence": record.evidence,
        "snr_db": _number(record.snr_db),
        "rssi_dbm": _number(rssi_dbm),
        "provenance": record.provenance,
        "connection": record.connection,
        "report_interval_seconds": record.report_interval_seconds,
        "delivery_pairs": [
            {"source": source, "connection": connection} for source, connection in record.deliveries
        ],
        "protocol": protocol,
        "network_id": network_id,
        "fixture": fixture,
    }


def _telemetry_values(row: ObservationHistoryRow) -> list[Values]:
    """Describe each metric of one copy, when the copy establishes whose metric it is."""
    metrics = row.payload.get("telemetry")
    node_id = subject_node_id(row) if metrics else None
    if not metrics or node_id is None:
        return []
    return [
        {
            "id": ingestion_identity("telemetry", row.receipt_id, str(index)),
            "packet": row.logical_id,
            "receipt_id": row.receipt_id,
            "received_at": row.received_at,
            "network_id": row.network_id,
            "node_id": node_id,
            "metric": metric["name"],
            "value": float(metric["value"]),
            "unit": metric["unit"],
            "fixture": False,
            "counts_as_traffic": row.counts_as_traffic,
        }
        for index, metric in enumerate(metrics)
    ]


def _catalog(session: Session, ids: set[str]) -> dict[str, tuple[str, str]]:
    catalog: dict[str, tuple[str, str]] = {}
    for page in batched(sorted(ids), CATALOG_PAGE, strict=False):
        rows = session.execute(
            select(NodeProjection.id, NodeProjection.protocol, NodeProjection.network_id).where(
                NodeProjection.id.in_(page)
            )
        )
        catalog.update({row.id: (row.protocol, row.network_id) for row in rows})
    return catalog


def _replace(
    session: Session, model: Fact, packet: str, ids: Sequence[str], desired: list[Values]
) -> list[Change]:
    """Write the facts that differ, and delete the ones that these packets no longer support.

    A copy that moved to another packet keeps its fact ID. Its row is updated or stored
    again when that packet is handled, whichever of the two packets comes first. Return
    each difference as the stored fact and the new one, where None means no such fact.
    """
    table = Base.metadata.tables[model.__tablename__]
    selected = select(table).where(table.c[packet].in_(ids))
    stored: dict[str, Values] = {
        row["id"]: _named(row) for row in session.execute(selected).mappings()
    }
    changed = [
        (before, values)
        for values in desired
        if (before := stored.pop(values["id"], None)) != values
    ]
    for page in batched(stored, WRITE_PAGE, strict=False):
        session.execute(delete(table).where(table.c.id.in_(page)))
    _upsert(session, model, [values for _, values in changed], only_fixtures=False)
    return [*changed, *((before, None) for before in stored.values())]


def _upsert(
    session: Session, model: Fact, rows: list[Values], *, only_fixtures: bool = True
) -> None:
    """Store complete rows. The statement is constant, so every page reuses its compiled form."""
    table = Base.metadata.tables[model.__tablename__]
    statement = insert(table)
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.id],
        set_={
            column.name: statement.excluded[column.name]
            for column in table.columns
            if column.name != "id"
        },
        where=table.c.fixture.is_(True) if only_fixtures else None,
    )
    for page in batched(rows, WRITE_PAGE, strict=False):
        session.execute(statement, list(page))
