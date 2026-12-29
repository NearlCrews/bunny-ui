"""Apply message deletions to the bounded packet sets held by the session service."""

from collections import defaultdict
from datetime import datetime, timedelta

from bunnyui.domain.messages import ConversationKey, TextState
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW
from bunnyui.ports.virtual_nodes import ReplayPacket
from bunnyui.storage.message_ingestion import conversation_id, native_id, purged_before
from bunnyui.storage.message_tables import ConversationRow, MessagePolicyRow, MessageRow
from bunnyui.storage.source_tables import SourceConfigurationRow
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session


def deleted_packets(
    session: Session, cached: tuple[ReplayPacket, ...]
) -> tuple[frozenset[ReplayPacket], frozenset[ReplayPacket]]:
    """Name the packets that were deleted, and those that no app may receive for now.

    Match without reading bodies. A conversation purge also covers unprojected packets. A
    packet long after a deleted message with its number can be a late copy of it, or a new
    message that the projector has not recorded yet.
    """
    grouped: dict[str, list[ReplayPacket]] = defaultdict(list)
    for packet in cached:
        grouped[packet.source_id].append(packet)
    deleted: set[ReplayPacket] = set()
    withheld: set[ReplayPacket] = set()
    for source_id, packets in grouped.items():
        source = session.get(SourceConfigurationRow, source_id)
        if source is None:
            deleted.update(packets)
            continue
        network = source.network_id
        policy = session.get(MessagePolicyRow, network)
        # A later configuration may reuse the channel slot for a different conversation.
        conversations: dict[ReplayPacket, str] = {}
        for item in packets:
            key = (
                ConversationKey.for_channel(network, item.channel_name or "")
                if item.to == 0xFFFFFFFF
                else ConversationKey.for_nodes(network, native_id(item.sender), native_id(item.to))
            )
            conversations[item] = conversation_id(key)
        known = {
            row.id: row
            for row in session.scalars(
                select(ConversationRow).where(ConversationRow.id.in_(set(conversations.values())))
            )
        }
        # A sender can use one number in several conversations, and again later in the same one.
        recorded: dict[tuple[str, int | None], dict[str, list[tuple[datetime, bool]]]] = (
            defaultdict(lambda: defaultdict(list))
        )
        for sender, number, conversation, at, state in session.execute(
            select(
                MessageRow.sender_id,
                MessageRow.packet_id,
                MessageRow.conversation_id,
                MessageRow.at,
                MessageRow.text_state,
            ).where(
                MessageRow.network_id == network,
                tuple_(MessageRow.sender_id, MessageRow.packet_id).in_(
                    [(native_id(p.sender), p.packet_id) for p in packets]
                ),
            )
        ):
            recorded[sender, number][conversation].append((at, state == TextState.DELETED))
        for item, identity in conversations.items():
            cutoff = purged_before(policy, known.get(identity))
            matches = recorded[native_id(item.sender), item.packet_id]
            # When channel metadata is unavailable, err on the side of withholding an
            # ambiguous packet.
            possible = [matches[identity]] if identity in known else list(matches.values())
            distances = [
                distance
                for rows in possible
                if (distance := _from_deleted(item.at, rows)) is not None
            ]
            if (cutoff is not None and item.at <= cutoff) or any(
                distance <= PROPAGATION_WINDOW for distance in distances
            ):
                deleted.add(item)
            elif distances:
                withheld.add(item)
    return frozenset(deleted), frozenset(withheld)


def _from_deleted(at: datetime, rows: list[tuple[datetime, bool]]) -> timedelta | None:
    """The distance to the closest recorded message, if its text was deleted."""
    distance = min((abs(moment - at) for moment, _ in rows), default=None)
    if any(removed for moment, removed in rows if abs(moment - at) == distance):
        return distance
    return None
