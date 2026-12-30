"""Find the notable packets of the last minutes, and say how each one is known to travel.

Stored facts choose the packets. Their paths come from the rules in `evidence.py`, applied
to the stored copies, so this view and the links of the workspace cannot disagree.
"""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from bunnyui.domain.command_routing import BROADCAST_ID
from bunnyui.domain.commands import CommandState, EvidenceKind
from bunnyui.domain.movements import (
    MAX_MOVEMENTS,
    MOVEMENT_AGE,
    QUIET_PERIOD,
    REQUEST_KINDS,
    Hearing,
    Movement,
    MovementKind,
    MovementNode,
    MovementPage,
    RoutePath,
)
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.rollups import ROLLUP_VERSION, UNRESOLVED_PREFIX, Grain, PacketScope
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.domain.workspace import MQTT_HOP, PacketRecord
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.evidence import is_reportable, link_samples, reception, route_paths
from bunnyui.storage.evidence_projection import PACKET_COLUMNS, history_copies
from bunnyui.storage.evidence_tables import TRACEROUTE_RECEIPTS, LinkFact, PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.meshcore_ingestion import known_hops
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.rollup_tables import RollupPacketRow
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sql_workspace import SqlValue, among, workspace_session
from bunnyui.storage.workspace_details import connected_radios
from sqlalchemy import BigInteger, ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

# Projection follows reception, so each read repeats the time just before its cursor.
OVERLAP = timedelta(minutes=1)
# One packet can reach hundreds of gateways. The first copies are enough to draw.
MAX_COPIES = 64
MAX_COMMANDS = 100
_EVERYONE = 0xFFFFFFFF
_DIRECT = frozenset({"local_reception", "gateway_reported_reception"})
_CHANNEL_MESSAGE = "grp_txt"
_KINDS: dict[str, MovementKind] = {
    "text_message": "message",
    "text_message_compressed": "message",
    "alert": "message",
    "traceroute": "route_request",
    # The packet types of MeshCore.
    "txt_msg": "message",
    _CHANNEL_MESSAGE: "message",
    "trace": "route",
}


@dataclass(frozen=True)
class _Requests:
    """What BunnyUI sent, by the packet that it sent and by the packet that answered."""

    rows: dict[str, CommandRow]
    # Commands that changed, or whose packet another radio heard, since the last read.
    fresh: frozenset[str]
    sent: dict[str, str]
    answers: dict[str, str]
    truncated: bool


class PostgresMovementRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database = database
        self._clock = clock

    def movements(self, after: datetime | None) -> MovementPage:
        until = self._clock()
        since = until - MOVEMENT_AGE
        fresh = max(since, min(after, until) - OVERLAP) if after else since
        with workspace_session(self._database) as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise RuntimeError("runtime state is missing")
            if state.fixture_mode:
                # Authored records have their own time, and no copies that show a path.
                return MovementPage(until.isoformat(), (), (), False)
            own = connected_radios(session, fixture_mode=False)
            requests = _requests(session, since, until, fresh)
            notable = _notable_packets(session, fresh)
            appeared, more = _appeared(session, fresh, own)
            packets = {*notable, *appeared, *requests.sent, *requests.answers}
            found = [
                movement
                for movement in _describe(session, packets, appeared, requests)
                if movement.command_id is None or movement.command_id in requests.fresh
            ]
            found.sort(key=lambda movement: (movement.at, movement.id), reverse=True)
            shown = found[:MAX_MOVEMENTS]
            return MovementPage(
                until.isoformat(),
                tuple(shown),
                _names(session, shown),
                more
                or requests.truncated
                or len(found) > len(shown)
                or len(notable) > MAX_MOVEMENTS,
            )


def _counted(since: datetime) -> tuple[ColumnElement[bool], ...]:
    return (
        ReceptionFact.received_at >= since,
        ReceptionFact.counts_as_traffic.is_(True),
        ReceptionFact.fixture.is_(False),
    )


def _notable_packets(session: Session, since: datetime) -> list[str]:
    """Name one packet more than a page holds, so that the reader learns about the rest."""
    newest = func.max(ReceptionFact.received_at)
    return list(
        session.scalars(
            select(PacketFact.id)
            .join(ReceptionFact, ReceptionFact.packet == PacketFact.id)
            .where(*_counted(since), PacketFact.packet_type.in_(_KINDS))
            .group_by(PacketFact.id)
            .order_by(newest.desc(), PacketFact.id)
            .limit(MAX_MOVEMENTS + 1)
        )
    )


def _same_sender(
    native_id: SqlValue, native_key: SqlValue
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """Match an identity in each protocol. Each has its own index, so test them apart."""
    row = ObservationHistoryRow
    return (
        row.native_sender == native_id,
        and_(row.protocol == Protocol.MESHCORE.value, row.native_key == native_key),
    )


def _appeared(
    session: Session, since: datetime, own: Collection[str]
) -> tuple[dict[str, datetime | None], bool]:
    """Find packets that ended a silence, with the time of the last reception before it.

    The second value says that more radios ended a silence than were looked at.

    A silence counts only if another radio of the network was heard in its first half.
    Otherwise nobody may have listened, and every radio would return at once.
    """
    firsts = (
        select(
            PacketFact.sender,
            PacketFact.id.label("packet"),
            ReceptionFact.received_at,
            NodeIdentityRow.network_id,
            NodeIdentityRow.native_id,
            NodeIdentityRow.native_key,
        )
        .ext(distinct_on(PacketFact.sender))
        .join(ReceptionFact, ReceptionFact.packet == PacketFact.id)
        .join(NodeIdentityRow, NodeIdentityRow.id == PacketFact.sender)
        .where(
            *_counted(since),
            ReceptionFact.updates_sender_last_heard.is_(True),
            ~PacketFact.sender.startswith(UNRESOLVED_PREFIX, autoescape=True),
            ~among(PacketFact.sender, own),
        )
        .order_by(PacketFact.sender, ReceptionFact.received_at, ReceptionFact.id)
        .subquery()
    )
    row = ObservationHistoryRow
    quiet = select(firsts).where(
        *(
            ~exists().where(
                row.network_id == firsts.c.network_id,
                same_sender,
                row.counts_as_traffic.is_(True),
                row.received_at < firsts.c.received_at,
                row.received_at >= firsts.c.received_at - QUIET_PERIOD,
                # The same bound for the whole statement, so that it opens only recent partitions.
                row.received_at >= since - QUIET_PERIOD,
            )
            for same_sender in _same_sender(firsts.c.native_id, firsts.c.native_key)
        )
    )
    found = session.execute(
        quiet.order_by(firsts.c.received_at.desc()).limit(MAX_MOVEMENTS + 1)
    ).all()
    more, found = len(found) > MAX_MOVEMENTS, found[:MAX_MOVEMENTS]
    before = _last_heard(session, since, [item.sender for item in found])
    appeared = {
        item.packet: before.get(item.sender)
        for item in found
        if item.sender not in before or _listened(session, item.network_id, item.received_at)
    }
    return appeared, more


def _last_heard(
    session: Session, before: datetime, senders: Collection[str]
) -> dict[str, datetime]:
    """Find the last reception of each silent sender, in detail or in a daily summary."""
    row, node, summary = ObservationHistoryRow, NodeIdentityRow, RollupPacketRow
    # A retired day has only its summary, which is older than all detail that is left.
    statements = [
        select(summary.sender, func.max(summary.bucket_start))
        .where(
            summary.version == ROLLUP_VERSION,
            summary.grain == Grain.DAILY.value,
            summary.scope == PacketScope.SENDER.value,
            among(summary.sender, senders),
            summary.bucket_start < before - QUIET_PERIOD - timedelta(days=1),
        )
        .group_by(summary.sender),
        *(
            select(node.id, func.max(row.received_at))
            .join(node, and_(row.network_id == node.network_id, same_sender))
            .where(
                among(node.id, senders),
                row.counts_as_traffic.is_(True),
                row.received_at < before,
            )
            .group_by(node.id)
            for same_sender in _same_sender(node.native_id, node.native_key)
        ),
    ]
    found: dict[str, datetime] = {}
    for statement in statements:
        found |= {sender: at for sender, at in session.execute(statement)}
    return found


def _listened(session: Session, network_id: str, at: datetime) -> bool:
    start = at - QUIET_PERIOD
    return bool(
        session.scalar(
            select(
                exists()
                .where(ReceptionFact.packet == PacketFact.id)
                .where(
                    *_counted(start),
                    ReceptionFact.received_at < start + QUIET_PERIOD / 2,
                    PacketFact.network_id == network_id,
                )
            )
        )
    )


def _recent_commands(since: datetime, until: datetime) -> Select[CommandRow]:
    return (
        select(CommandRow)
        .where(CommandRow.dispatched_at.between(since, until))
        .order_by(CommandRow.dispatched_at.desc(), CommandRow.sequence.desc())
    )


def recent_rule_request_at(session: Session, now: datetime) -> datetime | None:
    """Use the movement feed's indexed command window for the map's wake-up hint."""
    candidates = session.scalars(
        _recent_commands(now - timedelta(minutes=2), now).where(
            CommandRow.rule_id.is_not(None), CommandRow.operation.in_(REQUEST_KINDS.keys())
        )
    )
    for command in candidates:
        if _was_sent(command) or session.scalar(
            select(exists().where(_matches_dispatch(command), _peer_heard()))
        ):
            return command.dispatched_at
    return None


def _matches_dispatch(command: CommandRow) -> ColumnElement[bool]:
    assert command.dispatched_at is not None
    row = ObservationHistoryRow
    return and_(
        row.network_id == command.network_id,
        row.native_sender == node_number(command.physical_id),
        row.packet_id == command.packet_id,
        row.payload["native_destination"].astext == str(int(command.target_id[1:], 16)),
        row.received_at >= command.dispatched_at,
    )


def _peer_heard() -> ColumnElement[bool]:
    row = ObservationHistoryRow
    gateway = row.payload["gateway_id"].astext.cast(BigInteger)
    return and_(
        row.counts_as_traffic,
        gateway.between(1, _EVERYONE - 1),
        gateway != row.native_sender,
        row.payload["via_mqtt"].as_boolean().is_(False),
    )


def _requests(session: Session, since: datetime, until: datetime, fresh: datetime) -> _Requests:
    """Match recent commands with the packets that BunnyUI stored for them."""
    recent = session.scalars(_recent_commands(since, until).limit(MAX_COMMANDS + 1)).all()
    rows = {row.id: row for row in recent[:MAX_COMMANDS]}
    senders = {
        (mesh_node_id(row.network_id, node_number(row.physical_id)), row.packet_id): id
        for id, row in rows.items()
    }
    # The session gives a reply and its stored observation the same time of reception.
    replies = {
        (item["source_id"], datetime.fromisoformat(item["observed_at"]), item["origin_id"]): id
        for id, row in rows.items()
        for item in row.evidence
        if item["kind"] == EvidenceKind.REPLY and item["payload_decoded"]
    }
    row = ObservationHistoryRow
    sent: dict[str, str] = {}
    heard: set[str] = set()
    changed = {
        id
        for id, command in rows.items()
        if command.dispatched_at and max(command.dispatched_at, command.changed_at) >= fresh
    }
    if rows:
        for found in session.execute(
            select(
                row.logical_id,
                row.network_id,
                row.native_sender,
                row.packet_id,
                func.max(row.received_at).label("heard_at"),
                func.bool_or(_peer_heard()).label("peer_heard"),
            )
            .group_by(row.logical_id, row.network_id, row.native_sender, row.packet_id)
            .where(
                or_(*(_matches_dispatch(command) for command in rows.values())),
                row.received_at >= since,
            )
        ):
            sender = mesh_node_id(found.network_id, found.native_sender)
            sent[found.logical_id] = id = senders[sender, found.packet_id]
            if found.peer_heard:
                heard.add(id)
            if found.heard_at >= fresh:
                changed.add(id)
    answers: dict[str, str] = {}
    if replies:
        for found in session.execute(
            select(row.logical_id, row.source_id, row.received_at, row.native_sender).where(
                or_(
                    *(
                        and_(
                            row.received_at == at,
                            row.source_id == source_id,
                            row.native_sender == node_number(origin),
                        )
                        for source_id, at, origin in replies
                    )
                )
            )
        ):
            key = (found.source_id, found.received_at, f"!{found.native_sender:08x}")
            answers[found.logical_id] = replies[key]
    known = {id: row for id, row in rows.items() if id in heard or _was_sent(row)}
    return _Requests(known, frozenset(changed), sent, answers, len(recent) > MAX_COMMANDS)


def _was_sent(row: CommandRow) -> bool:
    """Check failed commands and MQTT paths for evidence beyond a dispatch.

    BunnyUI stores a dispatch before it writes to the radio. After a failure, the radio's own
    acknowledgment or error shows nothing, unless it says that every attempt went unanswered.
    """
    failed = row.state in {CommandState.REJECTED, CommandState.OUTCOME_UNKNOWN}
    if not failed and not row.request["target"]["mqtt_only"]:
        return True
    for item in row.evidence:
        kind = item["kind"]
        if kind in {EvidenceKind.TRANSMIT_REPORT, EvidenceKind.REPLY}:
            return True
        if (
            kind == EvidenceKind.BROKER_COPY
            and item["gateway_id"] != row.physical_id
            and not item["via_mqtt"]
        ):
            return True
        if kind in {EvidenceKind.ROUTING_ACK, EvidenceKind.ROUTING_ERROR} and (
            item["origin_id"] != row.physical_id or item["error_code"] == "max_retransmit"
        ):
            return True
    return False


def _describe(
    session: Session,
    ids: Collection[str],
    appeared: dict[str, datetime | None],
    requests: _Requests,
) -> list[Movement]:
    statement = select(*PACKET_COLUMNS).where(
        among(PacketFact.id, ids), PacketFact.fixture.is_(False)
    )
    packets = [
        PacketRecord(**{str(name): value for name, value in row.items()})
        for row in session.execute(statement).mappings()
    ]
    copies = _copies(session, [packet.id for packet in packets])
    reports = _copies(
        session,
        [packet.id for packet in packets if packet.packet_type == "traceroute"],
        reports=True,
    )
    found = {id: _sent(row) for id, row in requests.rows.items()}
    movements: list[Movement] = []
    for packet in packets:
        rows = copies.get(packet.id, [])
        if command := requests.sent.get(packet.id):
            # The command already says when it was sent, and by whom.
            if command in found:
                found[command] = replace(found[command], hearings=_hearings(packet, rows))
            continue
        movement = _observed(packet, rows, reports.get(packet.id, []))
        if movement is None:
            continue
        if command := requests.answers.get(packet.id):
            row = requests.rows[command]
            movement = replace(
                movement,
                kind="route" if movement.kind == "route" else "answer",
                operation=row.operation,
                command_id=command,
                by_rule=row.rule_id is not None,
            )
        elif packet.packet_type not in _KINDS:
            movement = replace(movement, heard_before=appeared.get(packet.id))
        movements.append(movement)
    return [*found.values(), *movements]


def _copies(
    session: Session, ids: Collection[str], *, reports: bool = False
) -> dict[str, list[ObservationHistoryRow]]:
    """Read bounded reception previews or the copies that supplied route evidence."""
    if not ids:
        return {}
    row = ObservationHistoryRow
    eligible = among(row.logical_id, ids)
    if reports:
        eligible = and_(
            eligible,
            row.payload["traceroute"]["request_id"].as_string().cast(BigInteger) > 0,
            or_(
                row.counts_as_traffic,
                and_(
                    row.payload["ingest_class"].as_string() == "local_report", ~row.possible_replay
                ),
            ),
        )
    order = func.row_number().over(
        partition_by=row.logical_id, order_by=(row.received_at, row.receipt_id)
    )
    ranked = (
        select(row.received_at, row.receipt_id, order.label("place")).where(eligible).subquery()
    )
    copies: defaultdict[str, list[ObservationHistoryRow]] = defaultdict(list)
    included = ranked.c.place <= MAX_COPIES
    if reports:
        recorded = TRACEROUTE_RECEIPTS.c
        # Keep the chosen directions even if a gap prevented every link in that direction.
        included = or_(
            included,
            row.receipt_id == recorded.forward_receipt,
            row.receipt_id == recorded.reverse_receipt,
            exists().where(
                LinkFact.packet == row.logical_id,
                LinkFact.source_id == row.source_id,
                LinkFact.observed_at == row.received_at,
                LinkFact.evidence.in_(("traceroute", MQTT_HOP)),
            ),
        )
    statement = (
        history_copies(among(row.logical_id, ids))
        .join(
            ranked,
            and_(row.received_at == ranked.c.received_at, row.receipt_id == ranked.c.receipt_id),
        )
        .order_by(row.received_at, row.receipt_id)
    )
    if reports:
        statement = statement.outerjoin(
            TRACEROUTE_RECEIPTS, TRACEROUTE_RECEIPTS.c.packet == row.logical_id
        )
    for copy in session.scalars(statement.where(included)):
        copies[copy.logical_id].append(copy)
    return copies


def _sent(row: CommandRow) -> Movement:
    assert row.dispatched_at is not None
    everyone = row.target_id == BROADCAST_ID
    return Movement(
        row.id,
        REQUEST_KINDS.get(row.operation, "message"),
        row.dispatched_at,
        row.network_id,
        mesh_node_id(row.network_id, node_number(row.physical_id)),
        None if everyone else mesh_node_id(row.network_id, node_number(row.target_id)),
        everyone,
        operation=row.operation,
        command_id=row.id,
        by_rule=row.rule_id is not None,
    )


def _observed(
    packet: PacketRecord,
    rows: list[ObservationHistoryRow],
    reports: list[ObservationHistoryRow],
) -> Movement | None:
    counted = [row for row in rows if row.counts_as_traffic]
    if not counted:
        return None
    hearings = _hearings(packet, rows)
    kind = _KINDS.get(packet.packet_type, "appeared")
    routes: tuple[RoutePath, ...] = ()
    if kind == "route_request" and reports:
        kind = "route"
        routes = route_paths(reports)
    return Movement(
        packet.id,
        kind,
        counted[0].received_at,
        packet.network_id,
        None if packet.sender.startswith(UNRESOLVED_PREFIX) else packet.sender,
        packet.destination,
        packet.packet_type == _CHANNEL_MESSAGE
        or any(row.payload["native_destination"] == _EVERYONE for row in counted),
        hearings,
        routes,
        internet_only=not hearings and all(_from_internet(row) for row in counted),
    )


def _hearings(packet: PacketRecord, rows: list[ObservationHistoryRow]) -> tuple[Hearing, ...]:
    """Name each radio that heard the packet once, a direct reception first.

    A broker's copy of a packet that was passed on says nothing about where it was in the
    air, so only its report of a direct reception counts. A packet that does not name its
    sender has no link, but a radio can still have heard it directly.
    """
    nameless = packet.sender.startswith(UNRESOLVED_PREFIX)
    reported = [row for row in rows if is_reportable(row)]
    found = {
        sample.record.receiver: Hearing(sample.record.receiver, True, None, sample.record.evidence)
        for sample in link_samples(packet, reported)
        if sample.record.evidence in _DIRECT and sample.record.transmitter == packet.sender
    }
    for row in rows:
        heard = reception(row)
        if (
            not row.counts_as_traffic
            or heard.receiver is None
            or heard.receiver == packet.sender
            or _from_internet(row)
        ):
            continue
        direct = nameless and heard.evidence in _DIRECT
        hops = None if direct else _unknown_hops(row)
        hearing = Hearing(heard.receiver, direct, hops, heard.evidence)
        if direct or heard.receiver not in found:
            found[heard.receiver] = hearing
    return tuple(found.values())


def _from_internet(row: ObservationHistoryRow) -> bool:
    return row.payload.get("connection", "mqtt") == "mqtt" or row.payload["via_mqtt"]


def _unknown_hops(row: ObservationHistoryRow) -> int | None:
    if row.protocol == Protocol.MESHCORE:
        return known_hops(row)
    start, left = row.payload["hop_start"], row.payload["hop_limit"]
    return start - left if 0 < start <= 7 and 0 <= left < start else None


def _names(session: Session, movements: Iterable[Movement]) -> tuple[MovementNode, ...]:
    ids: set[str | None] = set()
    names: dict[str, str] = {}
    for movement in movements:
        ids |= {movement.sender, movement.destination}
        ids |= {hearing.receiver for hearing in movement.hearings}
        ids |= {node for route in movement.routes for node in route.nodes}
        for route in movement.routes:
            names.update(
                (node, native)
                for node, native in zip(route.nodes, route.native_ids, strict=False)
                if node is not None and native is not None
            )
    rows = session.execute(
        select(NodeProjection.id, NodeProjection.name).where(
            among(NodeProjection.id, [id for id in ids if id is not None])
        )
    )
    names.update((row.id, row.name) for row in rows if row.name.strip())
    return tuple(MovementNode(node, names[node]) for node in sorted(names))
