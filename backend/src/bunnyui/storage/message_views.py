"""Read conversations and messages, with the text and delivery that belong to each."""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.analysis_evidence import PRESETS
from bunnyui.domain.message_views import (
    MAX_REACTIONS_PER_MESSAGE,
    MAX_UNREAD,
    REPLY_CLOCK_SKEW,
    CancelAuthority,
    Conversation,
    Message,
    MessageDecoding,
    MessageNode,
    MessagePolicy,
    MessagePreview,
    MessageReaction,
    MessageReception,
    RepliesToYou,
    ReplyPreview,
)
from bunnyui.domain.messages import (
    FILLABLE_TEXT,
    ConversationKind,
    MessageError,
    MessageOrigin,
    TextState,
)
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.identity_tables import NodeNameRow
from bunnyui.storage.message_delivery import (
    delivery_view,
    evidence_gateway_nodes,
    evidence_source_ids,
)
from bunnyui.storage.message_ingestion import own_radios, text_enabled
from bunnyui.storage.message_tables import (
    RECEIVED,
    UNREAD,
    ConversationRow,
    MessagePolicyRow,
    MessageReadRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    and_,
    case,
    column,
    func,
    or_,
    select,
    true,
    tuple_,
    values,
)
from sqlalchemy.orm import Session, aliased


def policy_view(network: NetworkRow, row: MessagePolicyRow | None) -> MessagePolicy:
    return MessagePolicy(
        network.id,
        network.name,
        store_direct=row is None or row.store_direct,
        revision=row.revision if row is not None else 0,
    )


def message_nodes(session: Session, wanted: Collection[tuple[str, str]]) -> dict[str, MessageNode]:
    """Name each node, given by its network and native ID, under its node ID."""
    if not wanted:
        return {}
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
    # A node can have had several short names, and the newest one comes last.
    short_names = {
        id: name
        for id, name in session.execute(
            select(NodeNameRow.node_id, NodeNameRow.name)
            .where(NodeNameRow.node_id.in_(ids), NodeNameRow.short)
            .order_by(NodeNameRow.seen_at, NodeNameRow.name)
        )
    }
    return {
        id: MessageNode(id, native, names.get(id), short_names.get(id), native in own[network])
        for id, (network, native) in ids.items()
    }


def _text_state(state: str, at: datetime, cutoff: datetime) -> TextState:
    if at <= cutoff and (state == TextState.STORED or state in FILLABLE_TEXT):
        return TextState.EXPIRED
    return TextState(state)


def _newest(
    session: Session, ids: Collection[str], cutoff: datetime
) -> dict[str, tuple[str, bool, str, str | None, str]]:
    """Return the sender, direction, origin, text, and text state of the newest message of each."""
    newest = (
        select(
            MessageRow.id,
            MessageRow.sender_id,
            MessageRow.outgoing,
            MessageRow.origin,
            MessageRow.at,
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
            newest.c.at,
            MessageTextRow.body,
            newest.c.text_state,
        )
        .select_from(ConversationRow)
        .join(newest, true())
        .outerjoin(
            MessageTextRow, and_(MessageTextRow.message_id == newest.c.id, newest.c.at > cutoff)
        )
        .where(ConversationRow.id.in_(ids))
    )
    return {
        id: (sender, outgoing, origin, body, _text_state(state, at, cutoff))
        for id, sender, outgoing, origin, at, body, state in found
    }


def everyone_channels(session: Session, networks: Collection[str]) -> set[str]:
    """Find the channel of each network that has the name of a modem preset.

    A radio gives its unnamed first channel this name. Two of them in one network keep their
    names, because nobody could tell which one is meant.
    """
    if not networks:
        return set()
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


def _mentions(session: Session, network: str) -> str | None:
    """Return the pattern of a text that names an own radio, by its ID or by its whole name."""
    nodes = message_nodes(session, {(network, native) for native in own_radios(session, network)})
    found: list[str] = []
    for node in nodes.values():
        found.append(re.escape(node.native_id))
        name = (node.name or "").strip()
        if name:
            # A name of one or two letters is also a word, so it needs the sign of a mention.
            found.append(("@" if len(name) < 3 else "") + re.escape(name))
    return rf"(?<!\w)(?:{'|'.join(found)})(?!\w)" if found else None


def _mentioning(session: Session, rows: Collection[MessageRow], cutoff: datetime) -> set[str]:
    """Return the IDs of the received messages that mention an own radio."""
    received: dict[str, list[str]] = {}
    for row in rows:
        stored = row.text_state == TextState.STORED and row.at > cutoff
        if row.counts_as_unread and not row.tapback and stored:
            received.setdefault(row.network_id, []).append(row.id)
    found: set[str] = set()
    for network, ids in received.items():
        pattern = _mentions(session, network)
        if pattern is not None:
            found.update(
                session.scalars(
                    select(MessageTextRow.message_id).where(
                        MessageTextRow.message_id.in_(ids),
                        MessageTextRow.body.op("~*")(pattern),
                    )
                )
            )
    return found


# How many messages of a conversation a search for replies reads.
REPLY_SCAN = 2_000


def replies_to_you(
    session: Session, conversations: Mapping[str, str], account: str, cutoff: datetime
) -> dict[str, RepliesToYou]:
    """Find what answers an own message or mentions an own radio, and was not reviewed.

    The conversations come with their networks. The condition comes before the limit, so
    answers between other people never hide one to this person. The search ends after the
    newest `REPLY_SCAN` messages, because nobody may ever open a busy channel.
    """
    parent = aliased(MessageRow)
    before = parent.at <= MessageRow.at
    # The same choice as `resolve_parent_id`.
    answers_own = (
        select(parent.outgoing)
        .where(
            parent.network_id == MessageRow.network_id,
            parent.packet_id == MessageRow.reply_to,
            parent.conversation_id == MessageRow.conversation_id,
            parent.id != MessageRow.id,
            parent.at <= MessageRow.at + REPLY_CLOCK_SKEW,
        )
        .order_by(
            before.desc(),
            case((before, parent.at)).desc(),
            parent.at,
        )
        .limit(1)
        .correlate(MessageRow)
        .scalar_subquery()
    )
    position = func.coalesce(MessageReadRow.reviewed_sequence, 0)
    newer = aliased(MessageRow)
    oldest_searched = (
        select(newer.sequence)
        .where(newer.conversation_id == ConversationRow.id, RECEIVED, newer.sequence > position)
        .order_by(newer.sequence.desc())
        .offset(REPLY_SCAN - 1)
        .limit(1)
        .correlate(ConversationRow, MessageReadRow)
        .scalar_subquery()
    )
    found: dict[str, RepliesToYou] = {}
    for network in sorted(set(conversations.values())):
        reasons: list[ColumnElement[bool]] = [
            and_(MessageRow.reply_to.is_not(None), func.coalesce(answers_own, False))
        ]
        pattern = _mentions(session, network)
        if pattern is not None:
            # Not an EXISTS, because PostgreSQL then matches every stored text first.
            mentions = (
                select(MessageTextRow.body.op("~*")(pattern))
                .where(MessageTextRow.message_id == MessageRow.id)
                .correlate(MessageRow)
                .scalar_subquery()
            )
            reasons.append(
                and_(
                    MessageRow.text_state == TextState.STORED.value,
                    func.coalesce(mentions, False),
                )
            )
        waiting = (
            select(MessageRow.id, MessageRow.sequence)
            .where(
                MessageRow.conversation_id == ConversationRow.id,
                RECEIVED,
                MessageRow.text_state != TextState.DELETED.value,
                MessageRow.at > cutoff,
                MessageRow.sequence > position,
                MessageRow.sequence >= func.coalesce(oldest_searched, 0),
                or_(*reasons),
            )
            .order_by(MessageRow.sequence)
            .limit(MAX_UNREAD)
            .correlate(ConversationRow, MessageReadRow)
            .lateral()
        )
        for conversation, reviewed, id, sequence in session.execute(
            select(ConversationRow.id, position, waiting.c.id, waiting.c.sequence)
            .outerjoin(
                MessageReadRow,
                and_(
                    MessageReadRow.conversation_id == ConversationRow.id,
                    MessageReadRow.account_id == account,
                ),
            )
            .outerjoin(waiting, true())
            .where(
                ConversationRow.id.in_(
                    id for id, place in conversations.items() if place == network
                )
            )
            .order_by(ConversationRow.id, waiting.c.sequence)
        ):
            first = found.get(conversation) or RepliesToYou(0, id, sequence, reviewed)
            found[conversation] = replace(first, count=first.count + (id is not None))
    return found


def conversation_views(
    session: Session, rows: Iterable[ConversationRow], account: str, cutoff: datetime
) -> tuple[Conversation, ...]:
    rows = tuple(rows)
    if not rows:
        return ()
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
    newest = _newest(session, ids, cutoff)
    nodes = message_nodes(
        session,
        {
            (row.network_id, native)
            for row in rows
            for native in (row.first_node_id, row.second_node_id)
            if native is not None
        }
        | {(row.network_id, newest[row.id][0]) for row in rows if row.id in newest},
    )
    everyone = everyone_channels(session, networks)
    position = func.coalesce(MessageReadRow.sequence, 0)
    waiting = (
        select(MessageRow.id)
        .where(
            MessageRow.conversation_id == ConversationRow.id,
            UNREAD,
            MessageRow.at > cutoff,
            MessageRow.sequence > position,
        )
        .limit(MAX_UNREAD)
        .correlate(ConversationRow, MessageReadRow)
        .subquery()
    )
    unread = select(func.count().label("count")).select_from(waiting).lateral()
    facts: dict[str, tuple[int, int]] = {
        id: (read, count)
        for id, read, count in session.execute(
            select(ConversationRow.id, position, unread.c.count)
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
    latest_bounds: dict[str, tuple[datetime | None, int]] = {
        cid: (at, seq or 0)
        for cid, at, seq in session.execute(
            select(
                MessageRow.conversation_id,
                func.max(MessageRow.at),
                func.max(MessageRow.sequence),
            )
            .where(MessageRow.conversation_id.in_(ids), MessageRow.tapback.is_(False))
            .group_by(MessageRow.conversation_id)
        )
    }
    replies = replies_to_you(session, {row.id: row.network_id for row in rows}, account, cutoff)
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
        read, count = facts[row.id]
        at, latest_seq = latest_bounds.get(row.id, (None, 0))
        preview = latest.get(row.id)
        kind = ConversationKind(row.kind)
        result.append(
            Conversation(
                id=row.id,
                network_id=row.network_id,
                kind=kind,
                channel=row.channel,
                everyone=row.id in everyone,
                nodes=tuple(nodes[id] for id in members[row.id]),
                stores_text=text_enabled(row.kind, policies.get(row.network_id), row),
                revision=row.revision,
                latest_at=at.astimezone(UTC) if at is not None else None,
                latest=preview,
                unread=count,
                read_sequence=read,
                latest_sequence=latest_seq,
                peer_wrote_last=(
                    kind is ConversationKind.DIRECT
                    and count > 0
                    and preview is not None
                    and not preview.outgoing
                ),
                replies_to_you=replies[row.id],
            )
        )
    return tuple(result)


def conversation_view(
    session: Session, conversation_id: str, account: str, cutoff: datetime
) -> Conversation:
    row = session.get(ConversationRow, conversation_id)
    if row is None:
        raise MessageError("conversation_not_found", 404)
    return conversation_views(session, (row,), account, cutoff)[0]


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
    body: str | None = field(repr=False)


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
    session: Session, rows: Collection[MessageRow], cutoff: datetime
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
                MessageRow.at > cutoff,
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
            text_state=_text_state(item.text_state, item.at, cutoff),
            body=item.body,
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
    """Read the first reactions to each of these messages."""
    parents = [row for row in rows if not row.tapback and row.packet_id is not None]
    if not parents:
        return {}
    shown = {row.id for row in parents}
    keys = {(row.network_id, row.conversation_id, row.packet_id) for row in parents}
    # A radio uses a packet ID again, so messages that are not shown can share one.
    sharing: dict[tuple[str, int], list[tuple[str, datetime]]] = {}
    for conversation_id, packet_id, message_id, at in session.execute(
        select(MessageRow.conversation_id, MessageRow.packet_id, MessageRow.id, MessageRow.at)
        .where(
            MessageRow.tapback.is_(False),
            tuple_(MessageRow.network_id, MessageRow.conversation_id, MessageRow.packet_id).in_(
                keys
            ),
        )
        .order_by(MessageRow.at, MessageRow.id)
    ):
        if packet_id is not None:
            sharing.setdefault((conversation_id, packet_id), []).append((message_id, at))
    # The same choice as `resolve_parent_id`: each message answers until the next one with its ID.
    periods: list[tuple[str, str, int, datetime, datetime]] = []
    for (conversation_id, packet_id), group in sharing.items():
        ends = [at for _, at in group[1:]] + [datetime.max.replace(tzinfo=UTC)]
        for place, ((message_id, at), end) in enumerate(zip(group, ends, strict=True)):
            start = at if place else at - REPLY_CLOCK_SKEW
            if message_id in shown and start < end:
                periods.append((message_id, conversation_id, packet_id, start, end))
    period = (
        values(
            column("parent_id", MessageRow.id.type),
            column("conversation_id", MessageRow.conversation_id.type),
            column("packet_id", BigInteger),
            column("start", DateTime(timezone=True)),
            column("end", DateTime(timezone=True)),
            name="period",
        )
        .data(periods)
        .alias("period")
    )
    # A crowd can react to one message, so the database keeps only the first ones of each.
    first = (
        select(MessageRow.id)
        .where(
            MessageRow.tapback.is_(True),
            MessageRow.conversation_id == period.c.conversation_id,
            MessageRow.reply_to == period.c.packet_id,
            MessageRow.at >= period.c.start,
            MessageRow.at < period.c.end,
        )
        .order_by(MessageRow.at, MessageRow.id)
        .limit(MAX_REACTIONS_PER_MESSAGE)
        .correlate(period)
        .lateral("first")
    )
    attached: dict[str, list[MessageRow]] = {}
    for parent_id, tapback in session.execute(
        select(period.c.parent_id, MessageRow)
        .select_from(period)
        .join(first, true())
        .join(MessageRow, MessageRow.id == first.c.id)
        .order_by(MessageRow.at, MessageRow.id)
    ):
        attached.setdefault(parent_id, []).append(tapback)
    return attached


def message_views(
    session: Session,
    rows: Collection[MessageRow],
    cutoff: datetime,
    *,
    authority: CancelAuthority | None = None,
    attach_reactions: bool = False,
) -> tuple[Message, ...]:
    if not rows:
        return ()
    reactions_by_parent = _attached_reactions(session, rows) if attach_reactions else {}
    reaction_rows = [tap for bucket in reactions_by_parent.values() for tap in bucket]
    all_rows = [*rows, *reaction_rows]
    answered = _answered_candidates(session, rows, cutoff)

    texts = {
        id: body
        for id, body in session.execute(
            select(MessageTextRow.message_id, MessageTextRow.body).where(
                MessageTextRow.message_id.in_([row.id for row in all_rows if row.at > cutoff])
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
    nodes = message_nodes(session, wanted_nodes)
    mentioning = _mentioning(session, rows, cutoff)

    def _build_reaction(row: MessageRow) -> MessageReaction:
        state = _text_state(row.text_state, row.at, cutoff)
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
        state = _text_state(row.text_state, row.at, cutoff)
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
                to_you=row.id in mentioning
                or (
                    row.counts_as_unread
                    and not row.tapback
                    and parent is not None
                    and parent.outgoing
                ),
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
