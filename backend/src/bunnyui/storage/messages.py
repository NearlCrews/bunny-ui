"""Change what is read, what is stored, and what is deleted.

Lock order, which `message_ingestion` shares: the policy of the network, then the
conversation, then its messages. A deletion therefore waits for a message that is being
stored, and a message that is stored later finds the deletion.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid7

from bunnyui.domain.command_routing import MAX_TEXT_BYTES
from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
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
from bunnyui.domain.messages import (
    FILLABLE_TEXT,
    ConversationKey,
    ConversationKind,
    MessageError,
    TextState,
)
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.ports.messages import MessageRoute
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.message_ingestion import (
    announce_messages,
    conversation_id,
    hold_projector,
    lock_conversation,
    lock_policy,
    native_id,
)
from bunnyui.storage.message_paging import list_conversations, message_page
from bunnyui.storage.message_search import search_messages
from bunnyui.storage.message_sending import message_route, message_senders
from bunnyui.storage.message_tables import (
    RECEIVED,
    UNREAD,
    ConversationRow,
    MessageInputRow,
    MessagePolicyRow,
    MessageReadRow,
    MessageRetentionRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.message_views import (
    conversation_view,
    message_views,
    policy_view,
    replies_to_you,
)
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
)
from bunnyui.storage.sources import release_request
from bunnyui.storage.summary_endings import update_summary_expiries
from bunnyui.storage.summary_sharing import stop_sharing_schedules
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

# Text that a later copy could still supply is deleted as well, so that it never arrives.
_REMOVABLE = tuple(state.value for state in {TextState.STORED, *FILLABLE_TEXT})


class PostgresMessageRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def conversations(
        self, account: str, *, before: str | None = None, limit: int = MAX_CONVERSATIONS
    ) -> ConversationList:
        with self._database.session("REPEATABLE READ") as session:
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            return list_conversations(session, account, cutoff, before=before, limit=limit)

    def conversation(self, conversation_id: str, account: str) -> Conversation:
        with self._database.session("REPEATABLE READ") as session:
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            return conversation_view(session, conversation_id, account, cutoff)

    def page(
        self,
        conversation_id: str,
        account: str,
        *,
        before: str | None = None,
        after: str | None = None,
        around: str | None = None,
        anchor: MessageAnchor | None = None,
        limit: int = 50,
        reactions: ReactionMode = "listed",
        authority: CancelAuthority | None = None,
    ) -> MessagePage:
        with self._database.session("REPEATABLE READ") as session:
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            return message_page(
                session,
                conversation_id,
                account,
                cutoff,
                before=before,
                after=after,
                around=around,
                anchor=anchor,
                limit=limit,
                reactions=reactions,
                authority=authority,
            )

    def search(
        self,
        query: MessageSearchQuery,
        *,
        authority: CancelAuthority | None = None,
    ) -> MessageSearchPage:
        with self._database.session("REPEATABLE READ") as session:
            return search_messages(session, query, self._clock(), authority=authority)

    def read(
        self, conversation_id: str, account: str, sequence: int, reviewed: int = 0
    ) -> ReadPosition:
        """Move the positions forward. A device that is behind changes nothing."""
        with self._database.session() as session:
            row = session.get(ConversationRow, conversation_id)
            if row is None:
                raise MessageError("conversation_not_found", 404)
            last = (
                session.scalar(
                    select(func.max(MessageRow.sequence)).where(
                        MessageRow.conversation_id == conversation_id
                    )
                )
                or 0
            )
            sequence = min(sequence, last)
            moved = self._advance(
                session, account, [(conversation_id, sequence, min(reviewed, last))]
            )
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            networks = {conversation_id: row.network_id}
            waiting = replies_to_you(session, networks, account, cutoff)[conversation_id]
            if not waiting.count and waiting.reviewed_sequence < sequence:
                # Nothing waits, so the next count does not have to look at these messages again.
                self._advance(session, account, [(conversation_id, sequence, sequence)])
                waiting = replace(waiting, reviewed_sequence=sequence)
            if moved:
                announce_messages(session)
            position = session.get_one(MessageReadRow, (account, conversation_id)).sequence
            return ReadPosition(conversation_id, position, waiting)

    @staticmethod
    def _advance(
        session: Session, account: str, positions: Sequence[tuple[str, int, int]]
    ) -> list[int]:
        """Move read and reviewed positions forward, and return the read ones that changed."""
        statement = insert(MessageReadRow).values(
            [
                {
                    "account_id": account,
                    "conversation_id": conversation_id,
                    "sequence": sequence,
                    "reviewed_sequence": reviewed,
                }
                for conversation_id, sequence, reviewed in positions
            ]
        )
        new = statement.excluded
        return list(
            session.scalars(
                statement.on_conflict_do_update(
                    index_elements=[MessageReadRow.account_id, MessageReadRow.conversation_id],
                    set_={
                        "sequence": func.greatest(MessageReadRow.sequence, new.sequence),
                        "reviewed_sequence": func.greatest(
                            MessageReadRow.reviewed_sequence, new.reviewed_sequence
                        ),
                    },
                    where=or_(
                        MessageReadRow.sequence < new.sequence,
                        MessageReadRow.reviewed_sequence < new.reviewed_sequence,
                    ),
                ).returning(MessageReadRow.sequence)
            )
        )

    def read_all(
        self,
        account: str,
        *,
        network_id: str | None = None,
        up_to_sequence: int | None = None,
    ) -> MarkAllReadResult:
        """Advance read positions monotonically for all unread conversations in scope."""
        with self._database.session() as session:
            if network_id is not None:
                _network(session, network_id)
            unread = and_(UNREAD, MessageRow.sequence > func.coalesce(MessageReadRow.sequence, 0))
            # A reply that was read but not reviewed waits without an unread message.
            unreviewed = MessageRow.sequence > func.coalesce(MessageReadRow.reviewed_sequence, 0)
            where_clauses: list[ColumnElement[bool]] = [
                or_(unread, unreviewed),
                MessageRow.at > session.get_one(MessageRetentionRow, 1).cutoff(self._clock()),
            ]
            if network_id is not None:
                where_clauses.append(MessageRow.network_id == network_id)
            if up_to_sequence is not None:
                where_clauses.append(MessageRow.sequence <= up_to_sequence)
            targets = session.execute(
                select(MessageRow.conversation_id, func.max(MessageRow.sequence))
                .outerjoin(
                    MessageReadRow,
                    and_(
                        MessageReadRow.conversation_id == MessageRow.conversation_id,
                        MessageReadRow.account_id == account,
                    ),
                )
                .where(RECEIVED, *where_clauses)
                .group_by(MessageRow.conversation_id)
                .order_by(MessageRow.conversation_id)
            ).all()
            if not targets:
                return MarkAllReadResult(updated=0, read_sequence=0)
            moved = self._advance(session, account, [(id, last, last) for id, last in targets])
            if moved:
                announce_messages(session)
                return MarkAllReadResult(updated=len(moved), read_sequence=max(moved))
            return MarkAllReadResult(updated=0, read_sequence=0)

    def open_direct(self, source_id: str, node_id: str, account: str) -> Conversation:
        """Return the conversation of a radio and a node, before its first message."""
        with self._database.session() as session:
            source = session.get(SourceConfigurationRow, source_id)
            if source is None:
                raise MessageError("source_not_found", 404)
            if source.kind != "direct":
                raise MessageError("source_not_command_radio", 409)
            node = session.get(NodeIdentityRow, node_id)
            if node is None:
                raise MessageError("node_not_found", 404)
            if node.protocol != Protocol.MESHTASTIC or node.native_id is None:
                raise MessageError("messaging_not_available", 409)
            if node.network_id != source.network_id:
                raise MessageError("different_network", 409)
            own, peer = str(source.settings["expected_node_id"]).lower(), native_id(node.native_id)
            if own == peer:
                raise MessageError("target_is_radio", 409)
            key = ConversationKey.for_nodes(source.network_id, own, peer)
            if session.get(ConversationRow, conversation_id(key)) is None:
                lock_conversation(session, key, self._clock())
                announce_messages(session)
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            return conversation_view(session, conversation_id(key), account, cutoff)

    # Sending

    def senders(self, conversation_id: str) -> MessageSenders:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get(RuntimeState, 1)
            conversation = session.get(ConversationRow, conversation_id)
            if state is None:
                raise MessageError("runtime_state_unavailable", 503)
            if conversation is None:
                raise MessageError("conversation_not_found", 404)
            return MessageSenders(
                str(state.epoch),
                state.transmissions_paused,
                MAX_TEXT_BYTES,
                message_senders(session, conversation),
            )

    def route(self, conversation_id: str, source_id: str, reply_to: str | None) -> MessageRoute:
        with self._database.session("REPEATABLE READ") as session:
            return message_route(session, conversation_id, source_id, reply_to)

    def sent(
        self, command_id: str, *, authority: CancelAuthority | None = None
    ) -> tuple[str, Message]:
        with self._database.session("REPEATABLE READ") as session:
            row = session.scalar(select(MessageRow).where(MessageRow.command_id == command_id))
            if row is None:
                raise MessageError("message_not_found", 404)
            cutoff = session.get_one(MessageRetentionRow, 1).cutoff(self._clock())
            return row.conversation_id, message_views(session, (row,), cutoff, authority=authority)[
                0
            ]

    def packet(self, conversation_id: str, message_id: str) -> int | None:
        with self._database.session() as session:
            return session.scalar(
                select(MessageRow.packet_id).where(
                    MessageRow.id == message_id, MessageRow.conversation_id == conversation_id
                )
            )

    # What is stored

    def retention(self) -> MessageRetention:
        with self._database.session() as session:
            row = session.get_one(MessageRetentionRow, 1)
            return MessageRetention(row.days, row.revision)

    def store_retention(
        self, revision: int, days: int, actor: str, request_key: str
    ) -> MessageRetention:
        action = "message.retention"
        key = f"{action}:{selection_fingerprint([actor, request_key])}"
        fingerprint = selection_fingerprint([revision, days])
        with self._database.session() as session:
            prior = lookup_request(
                session, key, fingerprint, expire=release_request, clock=self._clock
            )
            if prior is not None:
                return MessageRetention(int(prior["days"]), int(prior["revision"]))
            row = session.get_one(MessageRetentionRow, 1, with_for_update=True)
            _require_revision(row.revision, revision)
            now = self._clock()
            old = row.days
            if days != old:
                # Preserve what either limit expired, even before a sweep has run.
                cutoff = max(row.cutoff(now), now - timedelta(days=days))
                row.expired_through = cutoff
                update_summary_expiries(session, now, cutoff, old, days)
                row.days = days
                row.revision += 1
                record_change(session, action, "1", actor, f"{old} to {days} days", now)
            remember_request(
                session, key, fingerprint, {"days": days, "revision": row.revision}, now
            )
            return MessageRetention(days, row.revision)

    def store_channel(
        self,
        conversation_id: str,
        revision: int,
        stores_text: bool,
        account: str,
        actor: str,
        request_key: str,
    ) -> Conversation:
        def change(session: Session, now: datetime) -> str:
            row = _locked_conversation(session, conversation_id)
            if row.kind != ConversationKind.CHANNEL:
                raise MessageError("storage_follows_network", 409)
            _require_revision(row.revision, revision)
            if row.store_text and not stores_text:
                stop_sharing_schedules(
                    session, ConversationKind.CHANNEL, conversation_id, now, "summary_storage_off"
                )
            row.store_text = stores_text
            row.revision += 1
            return "on" if stores_text else "off"

        request = [conversation_id, revision, stores_text]
        change_once(
            self._database,
            self._clock,
            "conversation.storage",
            conversation_id,
            actor,
            request_key,
            request,
            change,
        )
        return self.conversation(conversation_id, account)

    def store_direct(
        self, network_id: str, revision: int, stores_text: bool, actor: str, request_key: str
    ) -> MessagePolicy:
        def change(session: Session, now: datetime) -> str:
            _network(session, network_id)
            row = lock_policy(session, network_id, change=True)
            _require_revision(row.revision, revision)
            if row.store_direct and not stores_text:
                stop_sharing_schedules(
                    session, ConversationKind.DIRECT, network_id, now, "summary_storage_off"
                )
            row.store_direct = stores_text
            row.revision += 1
            return "on" if stores_text else "off"

        request = [network_id, revision, stores_text]
        change_once(
            self._database,
            self._clock,
            "message_policy.save",
            network_id,
            actor,
            request_key,
            request,
            change,
        )
        with self._database.session("REPEATABLE READ") as session:
            return policy_view(
                _network(session, network_id), session.get(MessagePolicyRow, network_id)
            )

    # Deletion

    def delete_message(self, message_id: str, actor: str, request_key: str) -> None:
        def change(session: Session, _now: datetime) -> str:
            found = session.scalar(
                select(MessageRow.conversation_id).where(MessageRow.id == message_id)
            )
            if found is None:
                raise MessageError("message_not_found", 404)
            _locked_conversation(session, found)
            _delete_text(session, MessageRow.id == message_id)
            return "deleted"

        change_once(
            self._database,
            self._clock,
            "message.delete",
            message_id,
            actor,
            request_key,
            message_id,
            change,
        )

    def delete_conversation_text(self, conversation_id: str, actor: str, request_key: str) -> None:
        def change(session: Session, now: datetime) -> str:
            # A mixed batch can discard an input before locking this conversation
            # for another receipt. Wait for the whole batch before updating inputs.
            hold_projector(session)
            row = _locked_conversation(session, conversation_id)
            row.purged_before = max(row.purged_before or now, now)
            _delete_text(session, MessageRow.conversation_id == conversation_id)
            _delete_waiting(session, MessageInputRow.conversation_id == conversation_id)
            return "deleted"

        change_once(
            self._database,
            self._clock,
            "conversation.delete",
            conversation_id,
            actor,
            request_key,
            conversation_id,
            change,
        )

    def delete_all_text(self, actor: str, request_key: str) -> None:
        def change(session: Session, now: datetime) -> str:
            hold_projector(session)
            for network_id in _message_networks(session):
                policy = lock_policy(session, network_id, change=True)
                policy.purged_before = max(policy.purged_before or now, now)
            _delete_text(session, true())
            _delete_waiting(session, true())
            return "deleted"

        change_once(
            self._database, self._clock, "messages.delete", "all", actor, request_key, "all", change
        )


def change_once(
    database: Database,
    clock: Callable[[], datetime],
    action: str,
    target: str,
    actor: str,
    request_key: str,
    request: object,
    apply: Callable[[Session, datetime], str],
) -> str:
    """Apply a change once, record it without any name, and tell every open screen.

    Returns the target, which for an exact retry is the target of the first request.
    """
    key = f"{action}:{selection_fingerprint([actor, request_key])}"
    fingerprint = selection_fingerprint(request)
    with database.session() as session:
        prior = lookup_request(session, key, fingerprint, expire=release_request, clock=clock)
        if prior is not None:
            return str(prior["id"])
        now = clock()
        record_change(session, action, target, actor, apply(session, now), now)
        remember_request(session, key, fingerprint, {"id": target}, now)
        return target


def record_change(
    session: Session, action: str, target: str, actor: str, result: str, now: datetime
) -> None:
    session.add(
        AuditRow(
            id=str(uuid7()),
            occurred_at=now,
            actor_id=actor,
            action=action,
            target_id=target,
            result=result,
        )
    )
    announce_messages(session)


def _require_revision(actual: int, expected: int) -> None:
    if actual != expected:
        raise MessageError("revision_conflict", 409)


def _network(session: Session, network_id: str) -> NetworkRow:
    network = session.get(NetworkRow, network_id)
    if network is None:
        raise MessageError("network_not_found", 404)
    if network.protocol != Protocol.MESHTASTIC:
        raise MessageError("messaging_not_available", 409)
    return network


def _locked_conversation(session: Session, conversation_id: str) -> ConversationRow:
    network_id = session.scalar(
        select(ConversationRow.network_id).where(ConversationRow.id == conversation_id)
    )
    if network_id is not None:
        lock_policy(session, network_id)
        row = session.get(
            ConversationRow, conversation_id, with_for_update=True, populate_existing=True
        )
        if row is not None:
            return row
    raise MessageError("conversation_not_found", 404)


def _message_networks(session: Session) -> Collection[str]:
    """Name every network that has messages, or could get one, in the order of locking."""
    networks = select(NetworkRow.id).where(NetworkRow.protocol == Protocol.MESHTASTIC.value)
    return sorted(
        session.scalars(
            networks.union(select(MessagePolicyRow.network_id), select(ConversationRow.network_id))
        )
    )


def _delete_text(session: Session, chosen: ColumnElement[bool]) -> None:
    # The messages first, because maintenance locks them before their text.
    session.execute(
        update(MessageRow)
        .where(chosen, MessageRow.text_state.in_(_REMOVABLE))
        .values(text_state=TextState.DELETED.value)
        .execution_options(synchronize_session=False)
    )
    session.execute(
        delete(MessageTextRow).where(
            MessageTextRow.message_id.in_(select(MessageRow.id).where(chosen))
        )
    )


def _delete_waiting(session: Session, chosen: ColumnElement[bool]) -> None:
    session.execute(
        update(MessageInputRow)
        .where(chosen, MessageInputRow.body.is_not(None))
        .values(body=None)
        .execution_options(synchronize_session=False)
    )
