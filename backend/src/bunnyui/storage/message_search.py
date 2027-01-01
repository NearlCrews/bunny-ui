"""Private local search over stored message text, with bounded query work."""

from datetime import datetime

from bunnyui.domain.message_views import (
    MAX_MISSING_TEXT_COUNT,
    MAX_UNSEARCHABLE_CHANNELS,
    SEARCH_TIMEOUT_MS,
    CancelAuthority,
    MessageSearchHit,
    MessageSearchPage,
    MessageSearchQuery,
    UnsearchableChannel,
)
from bunnyui.domain.messages import ConversationKind, MessageError, TextState
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.storage.database import sqlstate
from bunnyui.storage.message_ingestion import native_id
from bunnyui.storage.message_paging import decode_message_cursor, encode_message_cursor
from bunnyui.storage.message_tables import (
    ConversationRow,
    MessageRetentionRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.message_views import everyone_channels, message_nodes, message_views
from bunnyui.storage.source_tables import NodeIdentityRow, SourceConfigurationRow
from sqlalchemy import ColumnElement, func, literal, or_, select, text, tuple_
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve_sender(session: Session, sender_id: str) -> tuple[str, str] | None:
    """Resolve a MessageNode.id to `(network_id, native_id)` across known nodes and own radios."""
    node = session.get(NodeIdentityRow, sender_id)
    if node is not None and node.protocol == Protocol.MESHTASTIC and node.native_id is not None:
        return node.network_id, native_id(node.native_id)
    radios = session.scalars(
        select(SourceConfigurationRow).where(SourceConfigurationRow.kind == "direct")
    )
    for radio in radios:
        expected = radio.settings.get("expected_node_id")
        if not isinstance(expected, str) or not expected:
            continue
        try:
            candidate = mesh_node_id(radio.network_id, node_number(expected))
        except ValueError:
            continue
        if candidate == sender_id:
            return radio.network_id, expected.lower()
    return None


def search_messages(
    session: Session,
    query: MessageSearchQuery,
    now: datetime,
    *,
    authority: CancelAuthority | None = None,
) -> MessageSearchPage:
    """Search stored local non-tapback message text with literal wildcard matching."""
    session.execute(text(f"SET LOCAL statement_timeout = '{SEARCH_TIMEOUT_MS}ms'"))
    try:
        return _execute_search(session, query, now, authority=authority)
    except DBAPIError as error:
        if sqlstate(error) == "57014":
            raise MessageError("search_timed_out", 503) from None
        raise


def _execute_search(
    session: Session,
    query: MessageSearchQuery,
    now: datetime,
    *,
    authority: CancelAuthority | None,
) -> MessageSearchPage:
    retention = session.get_one(MessageRetentionRow, 1)
    cutoff = retention.cutoff(now)
    if (
        query.conversation_id is not None
        and session.get(ConversationRow, query.conversation_id) is None
    ):
        raise MessageError("conversation_not_found", 404)

    sender_filter: tuple[str, str] | None = None
    sender_known = True
    if query.sender_id is not None:
        sender_filter = _resolve_sender(session, query.sender_id)
        sender_known = sender_filter is not None

    scope_filters: list[ColumnElement[bool]] = [MessageRow.tapback.is_(False)]
    if query.conversation_id is not None:
        scope_filters.append(MessageRow.conversation_id == query.conversation_id)
    if sender_filter is not None:
        scope_filters.append(MessageRow.network_id == sender_filter[0])
        scope_filters.append(MessageRow.sender_id == sender_filter[1])
    if query.since is not None:
        scope_filters.append(MessageRow.at >= query.since)
    if query.until is not None:
        scope_filters.append(MessageRow.at <= query.until)

    unsearchable_stmt = select(ConversationRow).where(
        ConversationRow.kind == ConversationKind.CHANNEL.value,
        ConversationRow.store_text.is_(False),
    )
    if query.conversation_id is not None:
        unsearchable_stmt = unsearchable_stmt.where(ConversationRow.id == query.conversation_id)
    unsearchable_rows = list(
        session.scalars(
            unsearchable_stmt.order_by(ConversationRow.channel, ConversationRow.id).limit(
                MAX_UNSEARCHABLE_CHANNELS + 1
            )
        )
    )
    unsearchable_truncated = len(unsearchable_rows) > MAX_UNSEARCHABLE_CHANNELS
    shown_unsearchable = unsearchable_rows[:MAX_UNSEARCHABLE_CHANNELS]
    unsearchable_everyone = everyone_channels(
        session, {row.network_id for row in shown_unsearchable}
    )
    unsearchable_channels = tuple(
        UnsearchableChannel(
            id=row.id,
            network_id=row.network_id,
            channel=row.channel or "",
            everyone=row.id in unsearchable_everyone,
        )
        for row in shown_unsearchable
    )

    if not sender_known:
        return MessageSearchPage(
            hits=(),
            next_before=None,
            retention_days=retention.days,
            unsearchable_channels=unsearchable_channels,
            unsearchable_channels_truncated=unsearchable_truncated,
            missing_text_count=0,
        )

    statement = (
        select(MessageRow)
        .join(MessageTextRow, MessageTextRow.message_id == MessageRow.id)
        .where(
            *scope_filters,
            MessageRow.text_state == TextState.STORED.value,
            MessageRow.at > cutoff,
        )
    )
    for term in query.terms:
        statement = statement.where(
            MessageTextRow.body.ilike(f"%{_escape_like(term)}%", escape="\\")
        )
    if query.before is not None:
        cursor_at, cursor_id = decode_message_cursor(query.before)
        statement = statement.where(
            tuple_(MessageRow.at, MessageRow.id) < tuple_(cursor_at, cursor_id)
        )
    rows = list(
        session.scalars(
            statement.order_by(MessageRow.at.desc(), MessageRow.id.desc()).limit(query.limit + 1)
        )
    )
    shown = rows[: query.limit]
    next_before = (
        encode_message_cursor(shown[-1].at, shown[-1].id) if len(rows) > query.limit else None
    )

    missing_subq = (
        select(literal(1))
        .select_from(MessageRow)
        .where(
            *scope_filters,
            or_(MessageRow.text_state != TextState.STORED.value, MessageRow.at <= cutoff),
        )
        .limit(MAX_MISSING_TEXT_COUNT)
        .subquery()
    )
    missing_text_count = session.scalar(select(func.count()).select_from(missing_subq)) or 0

    hits: tuple[MessageSearchHit, ...] = ()
    if shown:
        rendered = message_views(
            session, shown, cutoff, authority=authority, attach_reactions=False
        )
        conv_ids = {row.conversation_id for row in shown}
        convs = {
            row.id: row
            for row in session.scalars(
                select(ConversationRow).where(ConversationRow.id.in_(conv_ids))
            )
        }
        hit_everyone = everyone_channels(session, {conv.network_id for conv in convs.values()})
        direct_node_keys = {
            (conv.network_id, native)
            for conv in convs.values()
            if conv.kind == ConversationKind.DIRECT.value
            for native in (conv.first_node_id, conv.second_node_id)
            if native is not None
        }
        conv_nodes = message_nodes(session, direct_node_keys)
        built: list[MessageSearchHit] = []
        for row, message in zip(shown, rendered, strict=True):
            conv = convs[row.conversation_id]
            kind = ConversationKind(conv.kind)
            nodes = (
                tuple(
                    conv_nodes[mesh_node_id(conv.network_id, node_number(native))]
                    for native in (conv.first_node_id, conv.second_node_id)
                    if native is not None
                )
                if kind is ConversationKind.DIRECT
                else ()
            )
            built.append(
                MessageSearchHit(
                    conversation_id=conv.id,
                    conversation_kind=kind,
                    conversation_channel=conv.channel,
                    conversation_everyone=conv.id in hit_everyone,
                    conversation_nodes=nodes,
                    message=message,
                )
            )
        hits = tuple(built)

    return MessageSearchPage(
        hits=hits,
        next_before=next_before,
        retention_days=retention.days,
        unsearchable_channels=unsearchable_channels,
        unsearchable_channels_truncated=unsearchable_truncated,
        missing_text_count=missing_text_count,
    )
