"""Authorized reading, sending, storage choices, and deletion of messages."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid7

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.command_routing import (
    MAX_TAPBACK_BYTES,
    MAX_TEXT_BYTES,
    ChannelMessage,
    CommandError,
    CommandRequest,
    Operation,
)
from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
    MAX_CURSOR_LENGTH,
    MAX_MESSAGE_PAGE,
    MAX_SEARCH_PAGE,
    MAX_SEARCH_QUERY,
    MAX_SEARCH_TERMS,
    CancelAuthority,
    Conversation,
    ConversationList,
    MarkAllReadResult,
    Message,
    MessageAnchor,
    MessagePage,
    MessagePolicy,
    MessageRetention,
    MessageSearchPage,
    MessageSearchQuery,
    MessageSenders,
    ReactionMode,
    ReadPosition,
)
from bunnyui.domain.messages import MESSAGE_LIFETIME, MessageError
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import identifier
from bunnyui.ports.commands import CommandRepository
from bunnyui.ports.messages import MessageRepository
from bunnyui.services.auth import actor_id

READ = "messages:read"
# Deleting needs both, because the result shows that a message existed.
DELETE_PERMISSIONS = ("admin", READ)
STORAGE_PERMISSIONS = ("admin", READ)
# Sending needs both, because the answer shows the message as it is stored.
SEND_PERMISSIONS = ("messages:send", READ)
# A person who waits longer has moved on, and may have sent the message in another way.
EXPIRY = timedelta(minutes=10)
# Time for the attempts of the radio and the confirmation of a distant target.
RESPONSE_SECONDS = 120
_MAX_REVISION = 2**31 - 1
_MAX_SEQUENCE = 2**63 - 1


def _range(value: int, low: int, high: int, code: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise MessageError(code)


def _check_text(text: str) -> None:
    if not text.strip() or len(text.encode()) > MAX_TEXT_BYTES:
        raise MessageError("invalid_message_text")
    if any((ord(char) < 32 and char != "\n") or 127 <= ord(char) < 160 for char in text):
        raise MessageError("invalid_message_text")


def account_id(principal: Principal) -> str:
    """Name whose read positions apply. Every browser session belongs to the one owner."""
    return "owner" if principal.kind == "session" else actor_id(principal)


def cancel_authority(principal: Principal) -> CancelAuthority:
    return CancelAuthority(
        can_cancel_any="radio:command" in principal.permissions,
        actor=actor_id(principal),
        can_cancel_own={"messages:send", "messages:read"} <= principal.permissions,
    )


class MessageService:
    def __init__(
        self,
        repository: MessageRepository,
        commands: CommandRepository,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository, self._commands, self._clock = repository, commands, clock

    def conversations(
        self,
        principal: Principal,
        *,
        before: str | None = None,
        limit: int = MAX_CONVERSATIONS,
    ) -> ConversationList:
        require_permissions(principal, READ)
        if before is not None and not 1 <= len(before) <= MAX_CURSOR_LENGTH:
            raise MessageError("invalid_page_cursor")
        _range(limit, 1, MAX_CONVERSATIONS, "invalid_page_limit")
        return self._repository.conversations(account_id(principal), before=before, limit=limit)

    def page(
        self,
        principal: Principal,
        conversation_id: str,
        *,
        before: str | None = None,
        after: str | None = None,
        around: str | None = None,
        anchor: MessageAnchor | None = None,
        limit: int = 50,
        reactions: ReactionMode = "listed",
    ) -> MessagePage:
        require_permissions(principal, READ)
        identifier(conversation_id)
        if sum(item is not None for item in (before, after, around, anchor)) > 1:
            raise MessageError("invalid_page_cursor")
        for token in (before, after):
            if token is not None and not 1 <= len(token) <= MAX_CURSOR_LENGTH:
                raise MessageError("invalid_page_cursor")
        if around is not None:
            identifier(around)
        _range(limit, 1, MAX_MESSAGE_PAGE, "invalid_page_limit")
        return self._repository.page(
            conversation_id,
            account_id(principal),
            before=before,
            after=after,
            around=around,
            anchor=anchor,
            limit=limit,
            reactions=reactions,
            authority=cancel_authority(principal),
        )

    def search(
        self,
        principal: Principal,
        *,
        query: str = "",
        conversation_id: str | None = None,
        sender_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        before: str | None = None,
        limit: int = 25,
    ) -> MessageSearchPage:
        require_permissions(principal, READ)
        if len(query) > MAX_SEARCH_QUERY:
            raise MessageError("invalid_search_query")
        if any(ord(char) < 32 or 127 <= ord(char) < 160 for char in query):
            raise MessageError("invalid_search_query")
        seen_folded: set[str] = set()
        terms: list[str] = []
        for raw_term in query.strip().split():
            folded = raw_term.casefold()
            if folded not in seen_folded:
                seen_folded.add(folded)
                terms.append(raw_term)
        if len(terms) > MAX_SEARCH_TERMS:
            raise MessageError("invalid_search_query")
        if (
            not terms
            and conversation_id is None
            and sender_id is None
            and since is None
            and until is None
        ):
            raise MessageError("invalid_search_query")
        if conversation_id is not None:
            identifier(conversation_id)
        if sender_id is not None:
            identifier(sender_id)
        try:
            since_utc = since.astimezone(UTC) if since is not None else None
            until_utc = until.astimezone(UTC) if until is not None else None
        except OverflowError as error:
            raise MessageError("invalid_search_range") from error
        if since_utc is not None and until_utc is not None and since_utc > until_utc:
            raise MessageError("invalid_search_range")
        if before is not None and not 1 <= len(before) <= MAX_CURSOR_LENGTH:
            raise MessageError("invalid_page_cursor")
        _range(limit, 1, MAX_SEARCH_PAGE, "invalid_page_limit")
        return self._repository.search(
            MessageSearchQuery(
                terms=tuple(terms),
                conversation_id=conversation_id,
                sender_id=sender_id,
                since=since_utc,
                until=until_utc,
                before=before,
                limit=limit,
            ),
            authority=cancel_authority(principal),
        )

    def read(
        self, principal: Principal, conversation_id: str, sequence: int, reviewed: int = 0
    ) -> ReadPosition:
        require_permissions(principal, READ)
        identifier(conversation_id)
        for position in (sequence, reviewed):
            _range(position, 0, _MAX_SEQUENCE, "invalid_read_position")
        return self._repository.read(conversation_id, account_id(principal), sequence, reviewed)

    def read_all(
        self,
        principal: Principal,
        *,
        network_id: str | None = None,
        up_to_sequence: int | None = None,
    ) -> MarkAllReadResult:
        require_permissions(principal, READ)
        if network_id is not None:
            identifier(network_id)
        if up_to_sequence is not None:
            _range(up_to_sequence, 0, _MAX_SEQUENCE, "invalid_read_position")
        return self._repository.read_all(
            account_id(principal), network_id=network_id, up_to_sequence=up_to_sequence
        )

    def open_direct(self, principal: Principal, source_id: str, node_id: str) -> Conversation:
        require_permissions(principal, *SEND_PERMISSIONS)
        identifier(source_id)
        identifier(node_id)
        return self._repository.open_direct(source_id, node_id, account_id(principal))

    def senders(self, principal: Principal, conversation_id: str) -> MessageSenders:
        require_permissions(principal, *SEND_PERMISSIONS)
        identifier(conversation_id)
        return self._repository.senders(conversation_id)

    def send(
        self,
        principal: Principal,
        conversation_id: str,
        *,
        source_id: str,
        text: str,
        reply_to: str | None,
        tapback: bool,
        epoch: str,
        request_key: str,
    ) -> Message:
        """Queue one message. An exact retry returns the first one, and sends nothing again."""
        require_permissions(principal, *SEND_PERMISSIONS)
        identifier(conversation_id)
        identifier(source_id)
        if reply_to is not None:
            identifier(reply_to)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        _check_text(text)
        if tapback and ("\n" in text or len(text.encode()) > MAX_TAPBACK_BYTES):
            raise MessageError("invalid_tapback")
        if tapback and reply_to is None:
            raise MessageError("message_not_found", 404)
        actor = actor_id(principal)
        prior = self._commands.by_request(actor, request_key)
        if prior is None:
            route = self._repository.route(conversation_id, source_id, reply_to)
            if route.epoch != epoch:
                raise CommandError("command_restore_epoch", 409)
            now = self._clock()
            prior = self._commands.submit(
                CommandRequest(
                    id=str(uuid7()),
                    operation=Operation.CHANNEL_TEXT
                    if route.target.broadcast
                    else Operation.DIRECT_TEXT,
                    radio=route.radio,
                    target=route.target,
                    created_at=now,
                    expires_at=now + EXPIRY,
                    response_timeout_seconds=RESPONSE_SECONDS,
                    channel_index=route.channel_index,
                    message=ChannelMessage(
                        route.reply_to,
                        text,
                        tapback=tapback,
                        target_key=route.target_key,
                        channel_name=route.channel_name,
                    ),
                ),
                actor,
                request_key,
                epoch,
            )
        kept = prior.request.message
        if kept is None:
            raise CommandError("idempotency_conflict", 409)
        found, message = self._repository.sent(
            prior.request.id, authority=cancel_authority(principal)
        )
        # Two messages can have one packet ID, so only the packet names what was answered.
        answered = None if reply_to is None else self._repository.packet(conversation_id, reply_to)
        # Text that is not stored cannot be compared, and its digest would reveal a short one.
        if (
            (found, prior.request.radio.source_id) != (conversation_id, source_id)
            or kept.tapback != tapback
            or (kept.reply_to is None) != (reply_to is None)
            or answered != kept.reply_to
            or message.text not in {None, text}
        ):
            raise CommandError("idempotency_conflict", 409)
        return message

    def retention(self, principal: Principal) -> MessageRetention:
        require_permissions(principal, READ)
        return replace(
            self._repository.retention(),
            can_edit=principal.permissions.issuperset(STORAGE_PERMISSIONS),
        )

    def store_retention(
        self, principal: Principal, revision: int, days: int, request_key: str
    ) -> MessageRetention:
        require_permissions(principal, *STORAGE_PERMISSIONS)
        _range(revision, 0, _MAX_REVISION, "invalid_revision")
        _range(days, 1, MESSAGE_LIFETIME.days, "invalid_retention_days")
        current = self._repository.store_retention(revision, days, actor_id(principal), request_key)
        return replace(current, can_edit=True)

    def store_channel(
        self,
        principal: Principal,
        conversation_id: str,
        revision: int,
        stores_text: bool,
        request_key: str,
    ) -> Conversation:
        require_permissions(principal, *STORAGE_PERMISSIONS)
        identifier(conversation_id)
        _range(revision, 0, _MAX_REVISION, "invalid_revision")
        return self._repository.store_channel(
            conversation_id,
            revision,
            stores_text,
            account_id(principal),
            actor_id(principal),
            request_key,
        )

    def store_direct(
        self,
        principal: Principal,
        network_id: str,
        revision: int,
        stores_text: bool,
        request_key: str,
    ) -> MessagePolicy:
        require_permissions(principal, *STORAGE_PERMISSIONS)
        identifier(network_id)
        _range(revision, 0, _MAX_REVISION, "invalid_revision")
        return self._repository.store_direct(
            network_id, revision, stores_text, actor_id(principal), request_key
        )

    def delete_message(self, principal: Principal, message_id: str, request_key: str) -> None:
        require_permissions(principal, *DELETE_PERMISSIONS)
        identifier(message_id)
        self._repository.delete_message(message_id, actor_id(principal), request_key)

    def delete_conversation_text(
        self, principal: Principal, conversation_id: str, request_key: str
    ) -> None:
        require_permissions(principal, *DELETE_PERMISSIONS)
        identifier(conversation_id)
        self._repository.delete_conversation_text(conversation_id, actor_id(principal), request_key)

    def delete_all_text(self, principal: Principal, request_key: str) -> None:
        require_permissions(principal, *DELETE_PERMISSIONS)
        self._repository.delete_all_text(actor_id(principal), request_key)
