"""Read conversations and messages, with the text and delivery that belong to each."""

from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.analysis_evidence import PRESETS
from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
    MAX_UNREAD,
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
    MessageReception,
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
    authority: CancelAuthority | None = None,
) -> MessagePage:
    conversation = conversation_view(session, conversation_id, account)
    statement = select(MessageRow).where(MessageRow.conversation_id == conversation_id)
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
        message_views(session, conversation.network_id, shown, authority=authority),
        shown[-1].id if len(rows) > limit else None,
    )


def message_views(
    session: Session,
    network_id: str,
    rows: Collection[MessageRow],
    *,
    authority: CancelAuthority | None = None,
) -> tuple[Message, ...]:
    texts = {
        id: body
        for id, body in session.execute(
            select(MessageTextRow.message_id, MessageTextRow.body).where(
                MessageTextRow.message_id.in_([row.id for row in rows])
            )
        )
    }
    commands = {
        row.id: row
        for row in session.scalars(
            select(CommandRow).where(
                CommandRow.id.in_([row.command_id for row in rows if row.command_id is not None])
            )
        )
    }
    source_ids = {
        item["source_id"] for row in rows for item in row.receptions
    } | evidence_source_ids(commands.values())
    sources = {
        id: name
        for id, name in session.execute(
            select(SourceConfigurationRow.id, SourceConfigurationRow.settings["name"].astext).where(
                SourceConfigurationRow.id.in_(source_ids)
            )
        )
    }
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
    nodes = _nodes(session, {(network_id, row.sender_id) for row in rows})
    answered = _answered(session, network_id, rows)
    return tuple(
        Message(
            id=row.id,
            sequence=row.sequence,
            packet_id=row.packet_id,
            sender=nodes[mesh_node_id(network_id, node_number(row.sender_id))],
            at=row.at.astimezone(UTC),
            origin=MessageOrigin(row.origin),
            outgoing=row.outgoing,
            text=texts.get(row.id),
            text_state=TextState(row.text_state),
            answers_packet=row.reply_to is not None,
            reply_to=answered.get(row.id),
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
        )
        for row in rows
    )


def _answered(session: Session, network_id: str, rows: Collection[MessageRow]) -> dict[str, str]:
    """Find the message that each reply answers, in the same conversation.

    A sender can use a packet ID again, so the latest earlier message is the one.
    """
    packets = {row.reply_to for row in rows if row.reply_to is not None}
    if not packets:
        return {}
    found = session.execute(
        select(MessageRow.id, MessageRow.conversation_id, MessageRow.packet_id, MessageRow.at)
        .where(MessageRow.network_id == network_id, MessageRow.packet_id.in_(packets))
        .order_by(MessageRow.at)
    ).all()
    return {
        row.id: item.id
        for row in rows
        for item in found
        if (item.conversation_id, item.packet_id) == (row.conversation_id, row.reply_to)
        and item.at <= row.at
        and item.id != row.id
    }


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
