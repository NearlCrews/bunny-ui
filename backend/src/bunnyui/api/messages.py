"""Conversations, message text, read positions, and what is stored."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, permissions_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.message_views import (
    MAX_CONVERSATIONS,
    MAX_CURSOR_LENGTH,
    MAX_MESSAGE_PAGE,
    MAX_SEARCH_PAGE,
    Conversation,
    ConversationList,
    MarkAllReadResult,
    Message,
    MessageAnchor,
    MessagePage,
    MessagePolicy,
    MessageRetention,
    MessageSearchPage,
    MessageSenders,
    ReactionMode,
    ReadPosition,
)
from bunnyui.domain.messages import MESSAGE_LIFETIME
from bunnyui.services.messages import (
    DELETE_PERMISSIONS,
    READ,
    SEND_PERMISSIONS,
    STORAGE_PERMISSIONS,
    MessageService,
)
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Revision = Annotated[int, Field(ge=0, lt=2**31)]
Name = Annotated[str, Field(min_length=1, max_length=120)]


class ReadInput(Input):
    sequence: Annotated[int, Field(ge=0, lt=2**63)]
    # Replies up to here were reviewed. Reading alone does not review them.
    reviewed_sequence: Annotated[int, Field(ge=0, lt=2**63)] = 0


class MarkAllReadInput(Input):
    network_id: Annotated[str | None, Field(min_length=1, max_length=120)] = None
    up_to_sequence: Annotated[int | None, Field(ge=0, lt=2**63)] = None


class MessageSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = ""
    conversation_id: Annotated[str | None, Field(min_length=1, max_length=80)] = None
    sender_id: Annotated[str | None, Field(min_length=1, max_length=120)] = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    before: Annotated[str | None, Field(min_length=1, max_length=MAX_CURSOR_LENGTH)] = None
    limit: Annotated[int, Field(ge=1, le=MAX_SEARCH_PAGE)] = 25


class OpenConversationInput(Input):
    source_id: Name
    node_id: Name


class SendInput(Input):
    source_id: Name
    # The service counts bytes. This limit only refuses what could never fit.
    text: Annotated[str, Field(min_length=1, max_length=200)]
    # The message that this one answers, or reacts to.
    reply_to: Annotated[str | None, Field(min_length=1, max_length=80)] = None
    tapback: bool = False
    epoch: Annotated[str, Field(min_length=36, max_length=36)]


class ConversationStorageInput(Input):
    revision: Revision
    stores_text: bool


class MessagePolicyInput(Input):
    revision: Revision
    store_direct: bool


class MessageRetentionInput(Input):
    revision: Revision
    days: Annotated[int, Field(ge=1, le=MESSAGE_LIFETIME.days)]


def service(context: Context) -> MessageService:
    if context.messages is None:
        raise AuthError("message_service_unavailable", 503)
    return context.messages


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    reader, admin = context.require(READ), context.require("admin")
    sender = context.require("messages:send")
    also_reads = [Depends(reader)]

    @routes.get("/conversations", response_model=ConversationList, openapi_extra=policy(READ))
    def conversations(
        principal: Annotated[Principal, Depends(reader)],
        before: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_CONVERSATIONS)] = MAX_CONVERSATIONS,
    ) -> ConversationList:
        return service(context).conversations(principal, before=before, limit=limit)

    @routes.post(
        "/conversations",
        response_model=Conversation,
        dependencies=also_reads,
        openapi_extra=permissions_policy(SEND_PERMISSIONS, retried=False),
    )
    def open_direct(
        value: OpenConversationInput,
        principal: Annotated[Principal, Depends(sender)],
    ) -> Conversation:
        return service(context).open_direct(principal, value.source_id, value.node_id)

    @routes.post(
        "/messages/search",
        response_model=MessageSearchPage,
        openapi_extra=policy(READ),
    )
    def search(
        value: MessageSearchInput,
        principal: Annotated[Principal, Depends(reader)],
    ) -> MessageSearchPage:
        return service(context).search(
            principal,
            query=value.query,
            conversation_id=value.conversation_id,
            sender_id=value.sender_id,
            since=value.since,
            until=value.until,
            before=value.before,
            limit=value.limit,
        )

    @routes.get(
        "/conversations/{conversation_id}/messages",
        response_model=MessagePage,
        openapi_extra=policy(READ),
    )
    def page(
        conversation_id: str,
        principal: Annotated[Principal, Depends(reader)],
        before: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
        after: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
        around: Annotated[str | None, Query(max_length=80)] = None,
        anchor: Annotated[MessageAnchor | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_MESSAGE_PAGE)] = 50,
        reactions: Annotated[ReactionMode, Query()] = "listed",
    ) -> MessagePage:
        return service(context).page(
            principal,
            conversation_id,
            before=before,
            after=after,
            around=around,
            anchor=anchor,
            limit=limit,
            reactions=reactions,
        )

    @routes.get(
        "/conversations/{conversation_id}/senders",
        response_model=MessageSenders,
        dependencies=also_reads,
        openapi_extra=permissions_policy(SEND_PERMISSIONS, retried=False),
    )
    def senders(
        conversation_id: str, principal: Annotated[Principal, Depends(sender)]
    ) -> MessageSenders:
        return service(context).senders(principal, conversation_id)

    @routes.post(
        "/conversations/{conversation_id}/messages",
        response_model=Message,
        status_code=202,
        dependencies=also_reads,
        openapi_extra=permissions_policy(SEND_PERMISSIONS),
    )
    def send(
        conversation_id: str,
        value: SendInput,
        request: Request,
        principal: Annotated[Principal, Depends(sender)],
    ) -> Message:
        return service(context).send(
            principal, conversation_id, request_key=idempotency_key(request), **value.model_dump()
        )

    @routes.get("/message-retention", response_model=MessageRetention, openapi_extra=policy(READ))
    def retention(principal: Annotated[Principal, Depends(reader)]) -> MessageRetention:
        return service(context).retention(principal)

    @routes.put(
        "/message-retention",
        response_model=MessageRetention,
        openapi_extra=permissions_policy(STORAGE_PERMISSIONS),
    )
    def store_retention(
        value: MessageRetentionInput,
        request: Request,
        principal: Annotated[Principal, Depends(context.require_all(STORAGE_PERMISSIONS))],
    ) -> MessageRetention:
        return service(context).store_retention(
            principal, value.revision, value.days, idempotency_key(request)
        )

    @routes.put(
        "/conversations/read",
        response_model=MarkAllReadResult,
        openapi_extra=policy(READ),
    )
    def read_all(
        value: MarkAllReadInput,
        principal: Annotated[Principal, Depends(reader)],
    ) -> MarkAllReadResult:
        return service(context).read_all(
            principal, network_id=value.network_id, up_to_sequence=value.up_to_sequence
        )

    @routes.put(
        "/conversations/{conversation_id}/read",
        response_model=ReadPosition,
        openapi_extra=policy(READ),
    )
    def read(
        conversation_id: str,
        value: ReadInput,
        principal: Annotated[Principal, Depends(reader)],
    ) -> ReadPosition:
        return service(context).read(
            principal, conversation_id, value.sequence, value.reviewed_sequence
        )

    @routes.put(
        "/conversations/{conversation_id}/storage",
        response_model=Conversation,
        dependencies=also_reads,
        openapi_extra=permissions_policy(STORAGE_PERMISSIONS),
    )
    def store_channel(
        conversation_id: str,
        value: ConversationStorageInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Conversation:
        return service(context).store_channel(
            principal, conversation_id, value.revision, value.stores_text, idempotency_key(request)
        )

    @routes.put(
        "/message-policies/{network_id}",
        response_model=MessagePolicy,
        dependencies=also_reads,
        openapi_extra=permissions_policy(STORAGE_PERMISSIONS),
    )
    def store_direct(
        network_id: str,
        value: MessagePolicyInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> MessagePolicy:
        return service(context).store_direct(
            principal, network_id, value.revision, value.store_direct, idempotency_key(request)
        )

    @routes.delete(
        "/messages/{message_id}/text",
        status_code=204,
        dependencies=also_reads,
        openapi_extra=permissions_policy(DELETE_PERMISSIONS),
    )
    def delete_message(
        message_id: str, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> Response:
        service(context).delete_message(principal, message_id, idempotency_key(request))
        return Response(status_code=204)

    @routes.delete(
        "/conversations/{conversation_id}/text",
        status_code=204,
        dependencies=also_reads,
        openapi_extra=permissions_policy(DELETE_PERMISSIONS),
    )
    def delete_conversation_text(
        conversation_id: str, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> Response:
        service(context).delete_conversation_text(
            principal, conversation_id, idempotency_key(request)
        )
        return Response(status_code=204)

    @routes.delete(
        "/message-text",
        status_code=204,
        dependencies=also_reads,
        openapi_extra=permissions_policy(DELETE_PERMISSIONS),
    )
    def delete_all_text(
        request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> Response:
        service(context).delete_all_text(principal, idempotency_key(request))
        return Response(status_code=204)

    return routes
