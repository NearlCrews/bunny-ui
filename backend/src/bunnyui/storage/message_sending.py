"""Choose the radio for a message, and keep the message together with its command.

A message that BunnyUI sends enters its conversation in the transaction that queues it, so a
person never sees a message without its delivery, or the reverse. Locks follow those of the
command: first the command, then the policy, the conversation, and the message.
"""

from collections.abc import Iterable
from datetime import datetime
from uuid import uuid7

from bunnyui.domain.command_routing import (
    CommandError,
    CommandRadio,
    CommandRequest,
    CommandTarget,
    Operation,
)
from bunnyui.domain.commands import Command
from bunnyui.domain.message_views import MessageSender
from bunnyui.domain.messages import (
    ConversationKey,
    ConversationKind,
    MessageError,
    MessageOrigin,
    TextState,
    text_policy,
)
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.ports.messages import MessageRoute
from bunnyui.storage.command_routes import (
    mqtt_only_nodes,
    prepare_channel_route,
    prepare_node_route,
    radio_profile,
)
from bunnyui.storage.message_ingestion import (
    announce_messages,
    lock_conversation,
    lock_policy,
    purged_before,
    store_text,
    text_enabled,
)
from bunnyui.storage.message_tables import ConversationRow, MessageRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from sqlalchemy import select, update
from sqlalchemy.orm import Session

# The radio encrypts a direct message with the key of its target, and ignores the channel.
_DIRECT_CHANNEL = 0


def channel_names(session: Session, source_id: str) -> dict[int, str]:
    """Name the channels of a radio, as its last health report listed them."""
    health = session.get(SourceHealthRow, source_id)
    names: dict[str, str] = (
        health.payload.get("radio_channel_names", {}) if health is not None else {}
    )
    return {int(index): name for index, name in names.items()}


def _peer(conversation: ConversationRow, source: SourceConfigurationRow) -> str | None:
    """Return the node at the other end of a direct conversation of this radio."""
    nodes = {conversation.first_node_id, conversation.second_node_id}
    own = str(source.settings["expected_node_id"]).lower()
    return next(iter(nodes - {own}), None) if own in nodes else None


def _uplink_channels(session: Session, source_id: str) -> list[int]:
    """List the channels that a radio also sends over MQTT."""
    health = session.get(SourceHealthRow, source_id)
    return (health.payload.get("mqtt_uplink_channels") or []) if health is not None else []


def _target(session: Session, network_id: str, native_id: str) -> NodeIdentityRow | None:
    return session.get(NodeIdentityRow, mesh_node_id(network_id, node_number(native_id)))


def _target_problem(session: Session, node: NodeIdentityRow | None) -> str | None:
    """Explain why nobody but the target could be sure to read a direct message."""
    if node is None:
        return "command_target_not_found"
    if node.identity_state == "conflicted":
        return "identity_conflict"
    if node.public_key is None:
        return "direct_key_unknown"
    if node.id in mqtt_only_nodes(session, (node.id,)):
        return "message_path_mqtt_only"
    return None


def _channel_index(
    session: Session, conversation: ConversationRow, source_id: str, enabled: Iterable[int]
) -> int | None:
    if conversation.kind == ConversationKind.DIRECT:
        return _DIRECT_CHANNEL
    names = channel_names(session, source_id)
    matching = [index for index in enabled if names.get(index) == conversation.channel]
    return min(matching, default=None)


def message_senders(session: Session, conversation: ConversationRow) -> tuple[MessageSender, ...]:
    """List the radios that belong to a conversation, and why one of them cannot send."""
    sources = session.scalars(
        select(SourceConfigurationRow)
        .where(
            SourceConfigurationRow.network_id == conversation.network_id,
            SourceConfigurationRow.kind == "direct",
        )
        .order_by(SourceConfigurationRow.id)
    )
    result: list[MessageSender] = []
    for source in sources:
        problem = None
        if conversation.kind == ConversationKind.DIRECT:
            peer = _peer(conversation, source)
            if peer is None:
                continue
            problem = _target_problem(session, _target(session, source.network_id, peer))
        profile = radio_profile(session, source)
        index = _channel_index(session, conversation, source.id, profile.channel_indices)
        reason = profile.reason or problem or ("radio_channel_missing" if index is None else None)
        result.append(
            MessageSender(
                source.id,
                profile.name,
                profile.physical_id,
                reason is None,
                reason,
                index,
                conversation.kind == ConversationKind.CHANNEL
                and index in _uplink_channels(session, source.id),
            )
        )
    return tuple(result)


def message_route(
    session: Session, conversation_id: str, source_id: str, reply_to: str | None
) -> MessageRoute:
    """Name the radio, the target, and the answered packet of a new message, or refuse it."""
    conversation = session.get(ConversationRow, conversation_id)
    if conversation is None:
        raise MessageError("conversation_not_found", 404)
    source = session.get(SourceConfigurationRow, source_id)
    if source is None:
        raise MessageError("source_not_found", 404)
    if source.kind != "direct":
        raise MessageError("source_not_command_radio", 409)
    if source.network_id != conversation.network_id:
        raise MessageError("different_network", 409)
    index = _channel_index(
        session, conversation, source_id, radio_profile(session, source).channel_indices
    )
    radio: CommandRadio
    target: CommandTarget
    key: str | None = None
    if conversation.kind == ConversationKind.DIRECT:
        peer = _peer(conversation, source)
        if peer is None:
            raise MessageError("radio_not_in_conversation", 409)
        node = _target(session, source.network_id, peer)
        problem = _target_problem(session, node)
        if problem is not None:
            raise MessageError(problem, 409)
        assert node is not None and node.public_key is not None
        radio, target = prepare_node_route(session, node.id, source_id, _DIRECT_CHANNEL)
        key = node.public_key.hex()
        index = _DIRECT_CHANNEL
    else:
        if index is None:
            # An unready radio has its own reason, which says more than a missing channel.
            prepare_channel_route(session, source.network_id, source_id, 0)
            raise MessageError("radio_channel_missing", 409)
        radio, target = prepare_channel_route(session, source.network_id, source_id, index)
    state = session.get(RuntimeState, 1)
    if state is None:
        raise CommandError("runtime_state_unavailable", 503)
    packet = _answered_packet(session, conversation_id, reply_to) if reply_to else None
    return MessageRoute(radio, target, index, packet, key, str(state.epoch), conversation.channel)


def _answered_packet(session: Session, conversation_id: str, message_id: str) -> int:
    message = session.get(MessageRow, message_id)
    if message is None or message.conversation_id != conversation_id:
        raise MessageError("message_not_found", 404)
    if message.packet_id is None:
        # No other node knows a message that has not left.
        raise MessageError("message_not_sent_yet", 409)
    return message.packet_id


def _conversation_key(
    session: Session, request: CommandRequest, live_channel: str | None
) -> ConversationKey | None:
    radio, target = request.radio, request.target
    if not target.broadcast:
        return ConversationKey.for_nodes(radio.network_id, radio.physical_id, target.native_id)
    # The source's first health report may still be waiting for projection.
    name = live_channel if request.client is not None else None
    if name is None:
        name = channel_names(session, radio.source_id).get(request.channel_index)
    if (
        request.message is not None
        and request.message.channel_name is not None
        and name != request.message.channel_name
    ):
        raise CommandError("radio_channel_missing", 409)
    return ConversationKey.for_channel(radio.network_id, name) if name else None


def queued_channel(session: Session, request: CommandRequest) -> str | None:
    """Recover the intended channel of an older queued browser message."""
    if request.message is None or request.operation is not Operation.CHANNEL_TEXT:
        return None
    if request.message.channel_name is not None:
        return request.message.channel_name
    return session.scalar(
        select(ConversationRow.channel)
        .join(MessageRow, MessageRow.conversation_id == ConversationRow.id)
        .where(MessageRow.command_id == request.id, MessageRow.origin == MessageOrigin.WEB)
    )


def add_sent_message(
    session: Session,
    request: CommandRequest,
    now: datetime,
    *,
    rule: bool,
    live_channel: str | None = None,
) -> None:
    """Add the message of a new command to its conversation, under the storage rule."""
    message = request.message
    if message is None or request.radio.protocol is not Protocol.MESHTASTIC:
        return
    key = _conversation_key(session, request, live_channel)
    if key is None:
        if request.client is None and not rule:
            raise CommandError("radio_channel_missing", 409)
        # The packet still leaves. Without a name, its conversation is not known.
        return
    policy = lock_policy(session, key.network_id)
    conversation = lock_conversation(session, key, now)
    state = text_policy(
        now,
        now,
        enabled=text_enabled(key.kind, policy, conversation),
        purged_before=purged_before(policy, conversation),
    )
    row = MessageRow(
        id=str(uuid7()),
        conversation_id=conversation.id,
        network_id=key.network_id,
        sender_id=request.radio.physical_id,
        at=now,
        origin=MessageOrigin.APP
        if request.client is not None
        else MessageOrigin.RULE
        if rule
        else MessageOrigin.WEB,
        outgoing=True,
        command_id=request.id,
        counts_as_unread=False,
        text_state=TextState.UNAVAILABLE if state == TextState.STORED else state,
        conflicting=False,
        reply_to=message.reply_to,
        tapback=message.tapback or request.operation is Operation.CHANNEL_TAPBACK,
        verified=False,
        receptions=[],
    )
    session.add(row)
    session.flush()
    if state == TextState.STORED and message.text is not None:
        store_text(session, row, message.text)
    if not row.tapback:
        conversation.latest_at = (
            now if conversation.latest_at is None else max(conversation.latest_at, now)
        )
    announce_messages(session)


def name_sent_packet(session: Session, command: Command) -> None:
    """Give a message the ID of its packet, so that every copy that returns joins it."""
    if command.request.message is None or command.dispatch is None:
        return
    session.execute(
        update(MessageRow)
        .where(MessageRow.command_id == command.request.id)
        .values(packet_id=command.dispatch.packet_id)
        .execution_options(synchronize_session=False)
    )
