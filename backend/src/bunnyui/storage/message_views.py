"""Read conversations and messages, with the text and delivery that belong to each."""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.analysis_evidence import PRESETS
from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
    MAX_REACTIONS_PER_MESSAGE,
    MAX_UNREAD,
    REPLY_CLOCK_SKEW,
    CancelAuthority,
    Conversation,
    ConversationList,
    Message,
    MessageDecoding,
    MessageNode,
    MessagePage,
    MessagePolicy,
    MessagePreview,
    MessageRadio,
    MessageReaction,
    MessageReception,
    ReactionMode,
    ReplyPreview,
)
from bunnyui.domain.messages import ConversationKind, MessageError, MessageOrigin, TextState
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.message_delivery import (
    delivery_view,
    evidence_gateway_nodes,
    evidence_source_ids,
)
from bunnyui.storage.message_ingestion import own_radios, text_enabled
from bunnyui.storage.message_tables import (
    UNREAD,
    ConversationRow,
    MessagePolicyRow,
    MessageReadRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow
from sqlalchemy import and_, func, select, true, tuple_
from sqlalchemy.orm import Session


def policy_view(network: NetworkRow, row: MessagePolicyRow | None) -> MessagePolicy:
    return MessagePolicy(
        network.id,
        network.name,
        store_direct=row is None or row.store_direct,
        revision=row.revision if row is not None else 0,
    )


def list_conversations(session: Session, account: str) -> ConversationList:
    networks = session.execute(
        select(NetworkRow, MessagePolicyRow)
        .outerjoin(MessagePolicyRow, MessagePolicyRow.network_id == NetworkRow.id)
        .where(NetworkRow.protocol == Protocol.MESHTASTIC.value)
        .order_by(NetworkRow.name, NetworkRow.id)
    )
    rows = list(
        session.scalars(
            select(ConversationRow)
            .order_by(ConversationRow.latest_at.desc().nulls_last(), ConversationRow.id.desc())
            .limit(MAX_CONVERSATIONS + 1)
        )
    )
    radios = session.scalars(
        select(SourceConfigurationRow)
        .where(SourceConfigurationRow.kind == "direct")
        .order_by(SourceConfigurationRow.id)
    )
    return ConversationList(
        tuple(policy_view(network, row) for network, row in networks),
        tuple(MessageRadio(row.id, row.network_id, row.settings["name"]) for row in radios),
        conversation_views(session, rows[:MAX_CONVERSATIONS], account),
        len(rows) > MAX_CONVERSATIONS,
    )


def _nodes(session: Session, wanted: Collection[tuple[str, str]]) -> dict[str, MessageNode]:
    """Name each node, given by its network and native ID, under its node ID."""
    own = {network: own_radios(session, network) for network in {item[0] for item in wanted}}
    ids = {
        mesh_node_id(network, node_number(native)): (network, native) for network, native in wanted
    }
    names = {
        id: name
        for id, name in session.execute(
            select(NodeProjection.id, NodeProjection.name).where(NodeProjection.id.in_(ids))
        )
    }
    return {
        id: MessageNode(id, native, names.get(id), native in own[network])
        for id, (network, native) in ids.items()
    }


def _newest(
    session: Session, ids: Collection[str]
) -> dict[str, tuple[str, bool, str, str | None, str]]:
    """Return the sender, direction, origin, text, and text state of the newest message of each."""
    newest = (
        select(
            MessageRow.id,
            MessageRow.sender_id,
            MessageRow.outgoing,
            MessageRow.origin,
            MessageRow.text_state,
        )
        .where(MessageRow.conversation_id == ConversationRow.id, MessageRow.tapback.is_(False))
        .order_by(MessageRow.at.desc(), MessageRow.id.desc())
        .limit(1)
        .correlate(ConversationRow)
        .lateral()
    )
    found = session.execute(
        select(
            ConversationRow.id,
            newest.c.sender_id,
            newest.c.outgoing,
            newest.c.origin,
            MessageTextRow.body,
            newest.c.text_state,
        )
        .select_from(ConversationRow)
        .join(newest, true())
        .outerjoin(MessageTextRow, MessageTextRow.message_id == newest.c.id)
        .where(ConversationRow.id.in_(ids))
    )
    return {
        id: (sender, outgoing, origin, body, state)
        for id, sender, outgoing, origin, body, state in found
    }


def _everyone(session: Session, networks: Collection[str]) -> set[str]:
    """Find the channel of each network that has the name of a modem preset.

    A radio gives its unnamed first channel this name. Two of them in one network keep their
    names, because nobody could tell which one is meant.
    """
    found: dict[str, list[str]] = {}
    for network, id in session.execute(
        select(ConversationRow.network_id, ConversationRow.id).where(
            ConversationRow.network_id.in_(networks),
            ConversationRow.kind == ConversationKind.CHANNEL.value,
            ConversationRow.channel.in_(PRESETS - {"unknown"}),
        )
    ):
        found.setdefault(network, []).append(id)
    return {ids[0] for ids in found.values() if len(ids) == 1}


def conversation_views(
    session: Session, rows: Iterable[ConversationRow], account: str
) -> tuple[Conversation, ...]:
    rows = tuple(rows)
    ids = [row.id for row in rows]
    networks = {row.network_id for row in rows}
    policies = {
        row.network_id: row
        for row in session.scalars(
            select(MessagePolicyRow).where(MessagePolicyRow.network_id.in_(networks))
        )
    }
    members = {
        row.id: tuple(
            mesh_node_id(row.network_id, node_number(native))
            for native in (row.first_node_id, row.second_node_id)
            if native is not None
        )
        for row in rows
    }
    newest = _newest(session, ids)
    nodes = _nodes(
        session,
        {
            (row.network_id, native)
            for row in rows
            for native in (row.first_node_id, row.second_node_id)
            if native is not None
        }
        | {(row.network_id, newest[row.id][0]) for row in rows if row.id in newest},
    )
    everyone = _everyone(session, networks)
    position = func.coalesce(MessageReadRow.sequence, 0)
    waiting = (
        select(MessageRow.id)
        .where(
            MessageRow.conversation_id == ConversationRow.id, UNREAD, MessageRow.sequence > position
        )
        .limit(MAX_UNREAD)
        .correlate(ConversationRow, MessageReadRow)
        .subquery()
    )
    unread = select(func.count().label("count")).select_from(waiting).lateral()
    latest_at = (
        select(func.max(MessageRow.at))
        .where(MessageRow.conversation_id == ConversationRow.id, MessageRow.tapback.is_(False))
        .correlate(ConversationRow)
        .scalar_subquery()
    )
    facts: dict[str, tuple[int, int, datetime | None]] = {
        id: (read, count, at)
        for id, read, count, at in session.execute(
            select(ConversationRow.id, position, unread.c.count, latest_at)
            .outerjoin(
                MessageReadRow,
                and_(
                    MessageReadRow.conversation_id == ConversationRow.id,
                    MessageReadRow.account_id == account,
                ),
            )
            .join(unread, true())
            .where(ConversationRow.id.in_(ids))
        )
    }
    latest = {
        row.id: MessagePreview(
            nodes[mesh_node_id(row.network_id, node_number(sender))],
            outgoing,
            MessageOrigin(origin),
            body,
            TextState(state),
        )
        for row in rows
        if row.id in newest
        for sender, outgoing, origin, body, state in (newest[row.id],)
    }
    result: list[Conversation] = []
    for row in rows:
        read, count, at = facts[row.id]
        result.append(
            Conversation(
                id=row.id,
                network_id=row.network_id,
                kind=ConversationKind(row.kind),
                channel=row.channel,
                everyone=row.id in everyone,
                nodes=tuple(nodes[id] for id in members[row.id]),
                stores_text=text_enabled(row.kind, policies.get(row.network_id), row),
                revision=row.revision,
                latest_at=at.astimezone(UTC) if at is not None else None,
                latest=latest.get(row.id),
                unread=count,
                read_sequence=read,
            )
        )
    return tuple(result)


def conversation_view(session: Session, conversation_id: str, account: str) -> Conversation:
    row = session.get(ConversationRow, conversation_id)
    if row is None:
        raise MessageError("conversation_not_found", 404)
    return conversation_views(session, (row,), account)[0]


def message_page(
    session: Session,
    conversation_id: str,
    account: str,
    before: str | None,
    limit: int,
    *,
    reactions: ReactionMode = "listed",
    authority: CancelAuthority | None = None,
) -> MessagePage:
    conversation = conversation_view(session, conversation_id, account)
    statement = select(MessageRow).where(MessageRow.conversation_id == conversation_id)
    if reactions == "attached":
        statement = statement.where(MessageRow.tapback.is_(False))
    if before is not None:
        position = session.get(MessageRow, before)
        if position is None or position.conversation_id != conversation_id:
            raise MessageError("invalid_page_cursor")
        statement = statement.where(
            tuple_(MessageRow.at, MessageRow.id) < tuple_(position.at, position.id)
        )
    rows = list(
        session.scalars(
            statement.order_by(MessageRow.at.desc(), MessageRow.id.desc()).limit(limit + 1)
        )
    )
    shown = rows[:limit]
    return MessagePage(
        conversation,
        message_views(
            session,
            shown,
            authority=authority,
            attach_reactions=reactions == "attached",
        ),
        shown[-1].id if len(rows) > limit else None,
    )


@dataclass(frozen=True)
class _ParentCandidate:
    id: str
    conversation_id: str
    network_id: str
    sender_id: str
    packet_id: int
    at: datetime
    outgoing: bool
    text_state: str
    body: str | None


def resolve_parent_id(
    child_id: str,
    child_at: datetime,
    candidates: Sequence[tuple[str, datetime]],
) -> str | None:
    """Choose the parent message for a reply or reaction under clock skew and packet-ID reuse."""
    limit = child_at + REPLY_CLOCK_SKEW
    eligible = [(pid, pat) for pid, pat in candidates if pid != child_id and pat <= limit]
    if not eligible:
        return None
    earlier = [(pid, pat) for pid, pat in eligible if pat <= child_at]
    if earlier:
        return max(earlier, key=lambda item: (item[1], item[0]))[0]
    return min(eligible, key=lambda item: (item[1], item[0]))[0]


def _answered_candidates(
    session: Session, rows: Collection[MessageRow]
) -> dict[str, _ParentCandidate]:
    """Resolve the parent message of each reply, filtered by conversation in SQL."""
    keys = {
        (row.network_id, row.conversation_id, row.reply_to)
        for row in rows
        if row.reply_to is not None
    }
    if not keys:
        return {}
    found = session.execute(
        select(
            MessageRow.id,
            MessageRow.conversation_id,
            MessageRow.network_id,
            MessageRow.sender_id,
            MessageRow.packet_id,
            MessageRow.at,
            MessageRow.outgoing,
            MessageRow.text_state,
            MessageTextRow.body,
        )
        .outerjoin(
            MessageTextRow,
            and_(
                MessageTextRow.message_id == MessageRow.id,
                MessageRow.text_state == TextState.STORED.value,
            ),
        )
        .where(
            tuple_(MessageRow.network_id, MessageRow.conversation_id, MessageRow.packet_id).in_(
                keys
            )
        )
        .order_by(MessageRow.at.asc(), MessageRow.id.asc())
    ).all()
    by_key: dict[tuple[str, str, int], list[_ParentCandidate]] = {}
    by_id: dict[str, _ParentCandidate] = {}
    for item in found:
        if item.packet_id is None:
            continue
        candidate = _ParentCandidate(
            id=item.id,
            conversation_id=item.conversation_id,
            network_id=item.network_id,
            sender_id=item.sender_id,
            packet_id=item.packet_id,
            at=item.at.astimezone(UTC),
            outgoing=item.outgoing,
            text_state=item.text_state,
            body=item.body if item.text_state == TextState.STORED.value else None,
        )
        by_key.setdefault((item.network_id, item.conversation_id, item.packet_id), []).append(
            candidate
        )
        by_id[candidate.id] = candidate
    resolved: dict[str, _ParentCandidate] = {}
    for row in rows:
        if row.reply_to is None:
            continue
        group = by_key.get((row.network_id, row.conversation_id, row.reply_to))
        if not group:
            continue
        parent_id = resolve_parent_id(row.id, row.at.astimezone(UTC), [(c.id, c.at) for c in group])
        if parent_id is not None:
            resolved[row.id] = by_id[parent_id]
    return resolved


def _attached_reactions(
    session: Session, rows: Collection[MessageRow]
) -> dict[str, list[MessageRow]]:
    """Fetch reactions belonging to the given non-tapback parent rows in one companion batch."""
    parents = [row for row in rows if not row.tapback and row.packet_id is not None]
    if not parents:
        return {}
    by_conv: dict[str, set[int]] = {}
    parent_ids: set[str] = set()
    parent_keys: set[tuple[str, str, int]] = set()
    for row in parents:
        assert row.packet_id is not None
        by_conv.setdefault(row.conversation_id, set()).add(row.packet_id)
        parent_ids.add(row.id)
        parent_keys.add((row.network_id, row.conversation_id, row.packet_id))
    conv_packet_pairs = {(cid, pkt) for cid, pkts in by_conv.items() for pkt in pkts}
    tapbacks = list(
        session.scalars(
            select(MessageRow)
            .where(
                MessageRow.tapback.is_(True),
                tuple_(MessageRow.conversation_id, MessageRow.reply_to).in_(conv_packet_pairs),
            )
            .order_by(MessageRow.at.asc(), MessageRow.id.asc())
        )
    )
    if not tapbacks:
        return {}
    # Load all non-tapback parents sharing these packet IDs so reused packet IDs never cross-attach.
    candidates: dict[tuple[str, int], list[tuple[str, datetime]]] = {}
    for cid, pid, pkt, pat in session.execute(
        select(MessageRow.conversation_id, MessageRow.id, MessageRow.packet_id, MessageRow.at)
        .where(
            MessageRow.tapback.is_(False),
            tuple_(MessageRow.network_id, MessageRow.conversation_id, MessageRow.packet_id).in_(
                parent_keys
            ),
        )
        .order_by(MessageRow.at.asc(), MessageRow.id.asc())
    ):
        if pkt is not None:
            candidates.setdefault((cid, pkt), []).append((pid, pat.astimezone(UTC)))
    attached: dict[str, list[MessageRow]] = {}
    for tap in tapbacks:
        if tap.reply_to is None:
            continue
        group = candidates.get((tap.conversation_id, tap.reply_to))
        if not group:
            continue
        resolved = resolve_parent_id(tap.id, tap.at.astimezone(UTC), group)
        if resolved in parent_ids:
            bucket = attached.setdefault(resolved, [])
            if len(bucket) < MAX_REACTIONS_PER_MESSAGE:
                bucket.append(tap)
    return attached


def message_views(
    session: Session,
    rows: Collection[MessageRow],
    *,
    authority: CancelAuthority | None = None,
    attach_reactions: bool = False,
) -> tuple[Message, ...]:
    if not rows:
        return ()
    reactions_by_parent = _attached_reactions(session, rows) if attach_reactions else {}
    reaction_rows = [tap for bucket in reactions_by_parent.values() for tap in bucket]
    all_rows = [*rows, *reaction_rows]
    answered = _answered_candidates(session, rows)

    texts = {
        id: body
        for id, body in session.execute(
            select(MessageTextRow.message_id, MessageTextRow.body).where(
                MessageTextRow.message_id.in_([row.id for row in all_rows])
            )
        )
    }
    command_ids = [row.command_id for row in all_rows if row.command_id is not None]
    commands = (
        {
            row.id: row
            for row in session.scalars(select(CommandRow).where(CommandRow.id.in_(command_ids)))
        }
        if command_ids
        else {}
    )
    source_ids = {
        item["source_id"] for row in all_rows for item in row.receptions
    } | evidence_source_ids(commands.values())
    sources = (
        {
            id: name
            for id, name in session.execute(
                select(
                    SourceConfigurationRow.id, SourceConfigurationRow.settings["name"].astext
                ).where(SourceConfigurationRow.id.in_(source_ids))
            )
        }
        if source_ids
        else {}
    )
    gateway_ids = evidence_gateway_nodes(commands.values())
    gateways = (
        {
            id: name
            for id, name in session.execute(
                select(NodeProjection.id, NodeProjection.name).where(
                    NodeProjection.id.in_(gateway_ids)
                )
            )
        }
        if gateway_ids
        else {}
    )
    wanted_nodes = {(row.network_id, row.sender_id) for row in all_rows} | {
        (parent.network_id, parent.sender_id) for parent in answered.values()
    }
    nodes = _nodes(session, wanted_nodes)

    def _build_reaction(row: MessageRow) -> MessageReaction:
        state = TextState(row.text_state)
        return MessageReaction(
            id=row.id,
            sequence=row.sequence,
            packet_id=row.packet_id,
            sender=nodes[mesh_node_id(row.network_id, node_number(row.sender_id))],
            at=row.at.astimezone(UTC),
            origin=MessageOrigin(row.origin),
            outgoing=row.outgoing,
            text=texts.get(row.id) if state == TextState.STORED else None,
            text_state=state,
            verified=row.verified,
            conflicting=row.conflicting,
            receptions=tuple(_reception(item, sources) for item in row.receptions),
            delivery=delivery_view(
                commands.get(row.command_id),
                row.receptions,
                conflicting=row.conflicting,
                authority=authority,
                sources=sources,
                gateways=gateways,
            )
            if row.command_id
            else None,
            decoding=_decoding(row.decoded_by),
        )

    def _build_preview(parent: _ParentCandidate | None) -> ReplyPreview | None:
        if parent is None:
            return None
        state = TextState(parent.text_state)
        return ReplyPreview(
            id=parent.id,
            sender=nodes[mesh_node_id(parent.network_id, node_number(parent.sender_id))],
            outgoing=parent.outgoing,
            at=parent.at,
            text=parent.body if state == TextState.STORED else None,
            text_state=state,
        )

    result: list[Message] = []
    for row in rows:
        parent = answered.get(row.id)
        state = TextState(row.text_state)
        result.append(
            Message(
                id=row.id,
                sequence=row.sequence,
                packet_id=row.packet_id,
                sender=nodes[mesh_node_id(row.network_id, node_number(row.sender_id))],
                at=row.at.astimezone(UTC),
                origin=MessageOrigin(row.origin),
                outgoing=row.outgoing,
                text=texts.get(row.id) if state == TextState.STORED else None,
                text_state=state,
                answers_packet=row.reply_to is not None,
                reply_to=parent.id if parent is not None else None,
                reply_preview=_build_preview(parent),
                tapback=row.tapback,
                verified=row.verified,
                conflicting=row.conflicting,
                receptions=tuple(_reception(item, sources) for item in row.receptions),
                delivery=delivery_view(
                    commands.get(row.command_id),
                    row.receptions,
                    conflicting=row.conflicting,
                    authority=authority,
                    sources=sources,
                    gateways=gateways,
                )
                if row.command_id
                else None,
                decoding=_decoding(row.decoded_by),
                reactions=tuple(
                    _build_reaction(tap) for tap in reactions_by_parent.get(row.id, ())
                ),
            )
        )
    return tuple(result)


def _reception(item: dict[str, Any], sources: dict[str, str]) -> MessageReception:
    return MessageReception(
        source_id=item["source_id"],
        source_name=sources.get(item["source_id"]),
        received_at=datetime.fromisoformat(item["received_at"]),
        via_mqtt=item["via_mqtt"],
        snr_db=item["snr_db"],
        rssi_dbm=item["rssi_dbm"],
        hops_away=item["hops_away"],
        ingest_class=item["ingest_class"],
    )


def _decoding(value: dict[str, Any] | None) -> MessageDecoding | None:
    if value is None:
        return None
    return MessageDecoding(
        value["job_id"],
        value["channel_id"],
        value["key_revision"],
        datetime.fromisoformat(value["at"]),
    )
