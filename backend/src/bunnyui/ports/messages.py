"""What the message service needs from storage."""

from dataclasses import dataclass
from typing import Protocol

from bunnyui.domain.command_routing import CommandRadio, CommandTarget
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


@dataclass(frozen=True)
class MessageRoute:
    """The present path of a new message, and the packet that it answers."""

    radio: CommandRadio
    target: CommandTarget
    channel_index: int
    reply_to: int | None
    target_key: str | None
    epoch: str
    channel_name: str | None = None


class MessageRepository(Protocol):
    def retention(self) -> MessageRetention: ...

    def store_retention(
        self, revision: int, days: int, actor: str, request_key: str
    ) -> MessageRetention: ...

    """An account names whose read position applies. An exact retry of a change repeats nothing."""

    def conversations(
        self, account: str, *, before: str | None = None, limit: int = MAX_CONVERSATIONS
    ) -> ConversationList: ...

    def conversation(self, conversation_id: str, account: str) -> Conversation: ...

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
    ) -> MessagePage: ...

    def search(
        self,
        query: MessageSearchQuery,
        *,
        authority: CancelAuthority | None = None,
    ) -> MessageSearchPage: ...

    def read(
        self, conversation_id: str, account: str, sequence: int, reviewed: int = 0
    ) -> ReadPosition: ...

    def read_all(
        self,
        account: str,
        *,
        network_id: str | None = None,
        up_to_sequence: int | None = None,
    ) -> MarkAllReadResult: ...

    def open_direct(self, source_id: str, node_id: str, account: str) -> Conversation: ...

    def senders(self, conversation_id: str) -> MessageSenders: ...

    def route(self, conversation_id: str, source_id: str, reply_to: str | None) -> MessageRoute: ...

    def sent(
        self, command_id: str, *, authority: CancelAuthority | None = None
    ) -> tuple[str, Message]:
        """Return the conversation and the message of a command."""
        ...

    def packet(self, conversation_id: str, message_id: str) -> int | None:
        """Return the packet ID only for a sent or received message in this conversation."""
        ...

    def store_channel(
        self,
        conversation_id: str,
        revision: int,
        stores_text: bool,
        account: str,
        actor: str,
        request_key: str,
    ) -> Conversation: ...

    def store_direct(
        self, network_id: str, revision: int, stores_text: bool, actor: str, request_key: str
    ) -> MessagePolicy: ...

    def delete_message(self, message_id: str, actor: str, request_key: str) -> None: ...

    def delete_conversation_text(
        self, conversation_id: str, actor: str, request_key: str
    ) -> None: ...

    def delete_all_text(self, actor: str, request_key: str) -> None: ...
