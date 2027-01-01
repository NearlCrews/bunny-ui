"""Bidirectional keyset cursors and message page queries."""

import base64
import json
import re
from datetime import UTC, datetime
from typing import cast

from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
    MAX_CURSOR_LENGTH,
    MAX_UNREAD_TOTAL,
    CancelAuthority,
    ConversationList,
    MessageAnchor,
    MessagePage,
    MessageRadio,
    ReactionMode,
)
from bunnyui.domain.messages import MessageError
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import SourceError, identifier
from bunnyui.storage.message_tables import (
    UNREAD,
    ConversationRow,
    MessagePolicyRow,
    MessageReadRow,
    MessageRow,
)
from bunnyui.storage.message_views import (
    conversation_view,
    conversation_views,
    message_views,
    policy_view,
)
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow
from sqlalchemy import ColumnElement, and_, exists, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session

_CURSOR_VERSION = 1
_CURSOR_CHARS = re.compile(r"^[A-Za-z0-9_-]+$")


def _encode_json(payload: list[object]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(token) > MAX_CURSOR_LENGTH:
        raise MessageError("invalid_page_cursor")
    return token


def _decode_json(token: str) -> list[object]:
    if not 1 <= len(token) <= MAX_CURSOR_LENGTH or not _CURSOR_CHARS.fullmatch(token):
        raise MessageError("invalid_page_cursor")
    padded = token + "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        value: object = json.loads(decoded)
    except (ValueError, UnicodeDecodeError) as error:
        raise MessageError("invalid_page_cursor") from error
    if not isinstance(value, list):
        raise MessageError("invalid_page_cursor")
    items = cast(list[object], value)
    if len(items) != 3 or type(items[0]) is not int or items[0] != _CURSOR_VERSION:
        raise MessageError("invalid_page_cursor")
    return items


def _parse_utc(value: object) -> datetime:
    if not isinstance(value, str):
        raise MessageError("invalid_page_cursor")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise MessageError("invalid_page_cursor")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise MessageError("invalid_page_cursor") from error


def _parse_id(value: object) -> str:
    if not isinstance(value, str):
        raise MessageError("invalid_page_cursor")
    try:
        identifier(value)
    except SourceError as error:
        raise MessageError("invalid_page_cursor") from error
    return value


def encode_message_cursor(at: datetime, message_id: str) -> str:
    """Encode an opaque `(at, id)` message position cursor that survives row deletion."""
    return _encode_json([_CURSOR_VERSION, at.astimezone(UTC).isoformat(), message_id])


def decode_message_cursor(token: str) -> tuple[datetime, str]:
    parts = _decode_json(token)
    return _parse_utc(parts[1]), _parse_id(parts[2])


def encode_conversation_cursor(latest_at: datetime | None, conversation_id: str) -> str:
    """Encode an opaque `(latest_at, id)` conversation list cursor."""
    at_value = latest_at.astimezone(UTC).isoformat() if latest_at is not None else None
    return _encode_json([_CURSOR_VERSION, at_value, conversation_id])


def decode_conversation_cursor(token: str) -> tuple[datetime | None, str]:
    parts = _decode_json(token)
    at = None if parts[1] is None else _parse_utc(parts[1])
    return at, _parse_id(parts[2])


def list_conversations(
    session: Session,
    account: str,
    cutoff: datetime,
    *,
    before: str | None = None,
    limit: int = MAX_CONVERSATIONS,
) -> ConversationList:
    """List conversations newest-first with empty ones last, keyset pagination, and total unread."""
    networks = session.execute(
        select(NetworkRow, MessagePolicyRow)
        .outerjoin(MessagePolicyRow, MessagePolicyRow.network_id == NetworkRow.id)
        .where(NetworkRow.protocol == Protocol.MESHTASTIC.value)
        .order_by(NetworkRow.name, NetworkRow.id)
    )
    statement = select(ConversationRow).order_by(
        ConversationRow.latest_at.desc().nulls_last(), ConversationRow.id.desc()
    )
    if before is not None:
        cursor_at, cursor_id = decode_conversation_cursor(before)
        if cursor_at is not None:
            statement = statement.where(
                or_(
                    ConversationRow.latest_at.is_(None),
                    ConversationRow.latest_at < cursor_at,
                    and_(ConversationRow.latest_at == cursor_at, ConversationRow.id < cursor_id),
                )
            )
        else:
            statement = statement.where(
                ConversationRow.latest_at.is_(None), ConversationRow.id < cursor_id
            )
    rows = list(session.scalars(statement.limit(limit + 1)))
    shown = rows[:limit]
    truncated = len(rows) > limit
    next_before = (
        encode_conversation_cursor(shown[-1].latest_at, shown[-1].id)
        if truncated and shown
        else None
    )
    radios = session.scalars(
        select(SourceConfigurationRow)
        .where(SourceConfigurationRow.kind == "direct")
        .order_by(SourceConfigurationRow.id)
    )
    unread_subq = (
        select(literal(1))
        .select_from(MessageRow)
        .outerjoin(
            MessageReadRow,
            and_(
                MessageReadRow.conversation_id == MessageRow.conversation_id,
                MessageReadRow.account_id == account,
            ),
        )
        .where(
            UNREAD,
            MessageRow.at > cutoff,
            MessageRow.sequence > func.coalesce(MessageReadRow.sequence, 0),
        )
        .limit(MAX_UNREAD_TOTAL)
        .subquery()
    )
    unread_total = session.scalar(select(func.count()).select_from(unread_subq)) or 0
    max_sequence = session.scalar(select(func.coalesce(func.max(MessageRow.sequence), 0))) or 0
    return ConversationList(
        policies=tuple(policy_view(network, row) for network, row in networks),
        radios=tuple(MessageRadio(row.id, row.network_id, row.settings["name"]) for row in radios),
        conversations=conversation_views(session, shown, account, cutoff),
        truncated=truncated,
        unread_total=unread_total,
        max_sequence=max_sequence,
        next_before=next_before,
    )


def _resolve_before(session: Session, conversation_id: str, before: str) -> tuple[datetime, str]:
    try:
        return decode_message_cursor(before)
    except MessageError:
        pass
    try:
        identifier(before)
    except SourceError as error:
        raise MessageError("invalid_page_cursor") from error
    row = session.get(MessageRow, before)
    if row is None or row.conversation_id != conversation_id:
        raise MessageError("invalid_page_cursor")
    return row.at.astimezone(UTC), row.id


def _has_older(
    session: Session, base_filter: tuple[ColumnElement[bool], ...], row: MessageRow
) -> bool:
    return bool(
        session.scalar(
            select(
                exists().where(
                    *base_filter, tuple_(MessageRow.at, MessageRow.id) < tuple_(row.at, row.id)
                )
            )
        )
    )


def _has_newer(
    session: Session, base_filter: tuple[ColumnElement[bool], ...], row: MessageRow
) -> bool:
    return bool(
        session.scalar(
            select(
                exists().where(
                    *base_filter, tuple_(MessageRow.at, MessageRow.id) > tuple_(row.at, row.id)
                )
            )
        )
    )


def _around_row(
    session: Session,
    base_filter: tuple[ColumnElement[bool], ...],
    target: MessageRow,
    limit: int,
    *,
    want_older: int,
) -> tuple[list[MessageRow], str | None, str | None]:
    older = list(
        session.scalars(
            select(MessageRow)
            .where(
                *base_filter, tuple_(MessageRow.at, MessageRow.id) < tuple_(target.at, target.id)
            )
            .order_by(MessageRow.at.desc(), MessageRow.id.desc())
            .limit(limit)
        )
    )
    newer = list(
        session.scalars(
            select(MessageRow)
            .where(
                *base_filter, tuple_(MessageRow.at, MessageRow.id) > tuple_(target.at, target.id)
            )
            .order_by(MessageRow.at.asc(), MessageRow.id.asc())
            .limit(limit)
        )
    )
    remaining = limit - 1
    want_newer = remaining - want_older
    take_older = min(len(older), want_older)
    take_newer = min(len(newer), want_newer)
    short_newer = want_newer - take_newer
    if short_newer > 0:
        take_older = min(len(older), take_older + short_newer)
    short_older = want_older - take_older
    if short_older > 0:
        take_newer = min(len(newer), take_newer + short_older)
    shown = [*reversed(newer[:take_newer]), target, *older[:take_older]]
    has_older = len(older) > take_older
    has_newer = len(newer) > take_newer
    next_before = encode_message_cursor(shown[-1].at, shown[-1].id) if has_older else None
    next_after = encode_message_cursor(shown[0].at, shown[0].id) if has_newer else None
    return shown, next_before, next_after


def message_page(
    session: Session,
    conversation_id: str,
    account: str,
    cutoff: datetime,
    *,
    before: str | None = None,
    after: str | None = None,
    around: str | None = None,
    anchor: MessageAnchor | None = None,
    limit: int = 50,
    reactions: ReactionMode = "listed",
    authority: CancelAuthority | None = None,
) -> MessagePage:
    if sum(item is not None for item in (before, after, around, anchor)) > 1:
        raise MessageError("invalid_page_cursor")
    conversation = conversation_view(session, conversation_id, account, cutoff)
    base_filter: tuple[ColumnElement[bool], ...] = (
        (MessageRow.conversation_id == conversation_id, MessageRow.tapback.is_(False))
        if reactions == "attached"
        else (MessageRow.conversation_id == conversation_id,)
    )
    first_unread = (
        session.scalars(
            select(MessageRow)
            .where(
                MessageRow.conversation_id == conversation_id,
                UNREAD,
                MessageRow.at > cutoff,
                MessageRow.sequence > conversation.read_sequence,
            )
            .order_by(MessageRow.at.asc(), MessageRow.id.asc())
            .limit(1)
        ).one_or_none()
        if conversation.unread > 0
        else None
    )
    first_unread_id = first_unread.id if first_unread is not None else None

    next_before: str | None
    next_after: str | None
    anchor_id: str | None = None

    if before is not None:
        cursor_at, cursor_id = _resolve_before(session, conversation_id, before)
        rows = list(
            session.scalars(
                select(MessageRow)
                .where(
                    *base_filter,
                    tuple_(MessageRow.at, MessageRow.id) < tuple_(cursor_at, cursor_id),
                )
                .order_by(MessageRow.at.desc(), MessageRow.id.desc())
                .limit(limit + 1)
            )
        )
        shown = rows[:limit]
        next_before = (
            encode_message_cursor(shown[-1].at, shown[-1].id) if len(rows) > limit else None
        )
        next_after = (
            encode_message_cursor(shown[0].at, shown[0].id)
            if shown and _has_newer(session, base_filter, shown[0])
            else None
        )
    elif after is not None:
        cursor_at, cursor_id = decode_message_cursor(after)
        rows = list(
            session.scalars(
                select(MessageRow)
                .where(
                    *base_filter,
                    tuple_(MessageRow.at, MessageRow.id) > tuple_(cursor_at, cursor_id),
                )
                .order_by(MessageRow.at.asc(), MessageRow.id.asc())
                .limit(limit + 1)
            )
        )
        shown = list(reversed(rows[:limit]))
        next_after = encode_message_cursor(shown[0].at, shown[0].id) if len(rows) > limit else None
        next_before = (
            encode_message_cursor(shown[-1].at, shown[-1].id)
            if shown and _has_older(session, base_filter, shown[-1])
            else None
        )
    elif around is not None:
        target = session.scalars(
            select(MessageRow).where(
                MessageRow.id == around,
                MessageRow.conversation_id == conversation_id,
                MessageRow.tapback.is_(False),
            )
        ).one_or_none()
        if target is None:
            raise MessageError("message_not_found", 404)
        shown, next_before, next_after = _around_row(
            session, base_filter, target, limit, want_older=(limit - 1) // 2
        )
        anchor_id = target.id
    elif anchor == "unread" and first_unread is not None:
        shown, next_before, next_after = _around_row(
            session, base_filter, first_unread, limit, want_older=min(5, (limit - 1) // 2)
        )
        anchor_id = first_unread.id
    else:
        rows = list(
            session.scalars(
                select(MessageRow)
                .where(*base_filter)
                .order_by(MessageRow.at.desc(), MessageRow.id.desc())
                .limit(limit + 1)
            )
        )
        shown = rows[:limit]
        next_before = (
            encode_message_cursor(shown[-1].at, shown[-1].id) if len(rows) > limit else None
        )
        next_after = None

    return MessagePage(
        conversation=conversation,
        messages=message_views(
            session,
            shown,
            cutoff,
            authority=authority,
            attach_reactions=reactions == "attached",
        ),
        next_before=next_before,
        next_after=next_after,
        anchor_id=anchor_id,
        first_unread_id=first_unread_id,
    )
