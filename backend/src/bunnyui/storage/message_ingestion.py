"""Turn received text packets into messages, inside the transaction that classifies them.

Admission decides whether text may be stored at all, and the projector decides again under
locks, because a deletion or a changed setting can come between them.

Lock order: the policy of the network, then the conversation, then its messages. A
transaction that touches several of one kind first waits for the projector, see `hold_projector`.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import uuid4, uuid7

from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation
from bunnyui.domain.messages import (
    FILLABLE_TEXT,
    MAX_RECEPTIONS,
    MESSAGE_LIFETIME,
    TEXT_PORT,
    ConversationKey,
    ConversationKind,
    MessageOrigin,
    TextState,
    text_policy,
)
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW, REPLAY_WINDOW
from bunnyui.storage.ingest_tables import ObservationHistoryRow, ingestion_identity
from bunnyui.storage.message_tables import (
    ConversationRow,
    MessageInputRow,
    MessagePolicyRow,
    MessageRetentionRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.position_projection import is_native_node
from bunnyui.storage.source_tables import ChannelRow, SourceConfigurationRow, SourceHealthRow
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import and_, delete, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

MESSAGES_CHANGED = "messages.changed"
_CHANGED = "messages_changed"
_BROADCAST = 0xFFFFFFFF


def announce_messages(session: Session) -> None:
    """Queue one event that names nothing, because every observer can receive it."""
    queue_work(session, MESSAGES_CHANGED, {}, f"{MESSAGES_CHANGED}:{uuid4()}")


def take_change(session: Session) -> bool:
    """Report once whether this transaction stored or changed a message."""
    return bool(session.info.pop(_CHANGED, False))


def conversation_id(key: ConversationKey) -> str:
    return ingestion_identity("conversation", *key.parts)


def native_id(value: int) -> str:
    return f"!{value:08x}"


def own_radios(session: Session, network_id: str) -> frozenset[str]:
    """Name the radios of one network that BunnyUI is configured to use."""
    settings = SourceConfigurationRow.settings
    found = session.scalars(
        select(settings["expected_node_id"].astext).where(
            SourceConfigurationRow.kind == "direct",
            SourceConfigurationRow.network_id == network_id,
        )
    )
    return frozenset(value.lower() for value in found if value)


def message_key(session: Session, network_id: str, seen: MeshObservation) -> ConversationKey | None:
    """Name the conversation of a readable text packet, or return none.

    A direct message between two other nodes keeps only its packet metadata.
    """
    if (
        seen.protocol != Protocol.MESHTASTIC
        or seen.port != TEXT_PORT
        or seen.packet_id == 0
        or not is_native_node(seen.native_sender)
    ):
        return None
    if seen.native_destination == _BROADCAST:
        return ConversationKey.for_channel(network_id, seen.channel) if seen.channel else None
    if not is_native_node(seen.native_destination) or seen.native_destination == seen.native_sender:
        return None
    assert seen.native_sender is not None and seen.native_destination is not None
    nodes = native_id(seen.native_sender), native_id(seen.native_destination)
    if not own_radios(session, network_id) & set(nodes):
        return None
    return ConversationKey.for_nodes(network_id, *nodes)


def written_at(seen: MeshObservation) -> datetime | None:
    """Return when a message was sent, as far as its source can tell.

    A broker can keep a packet for years, and delivers it again at every connection. Such a
    copy counts from the time that its gateway reported. Without one, its age is unknown.
    """
    if seen.ingest_class != "retained":
        return seen.received_at
    if seen.reported_at is None or seen.reported_time_state != "plausible":
        return None
    return min(seen.reported_at, seen.received_at)


def text_enabled(
    kind: str, policy: MessagePolicyRow | None, conversation: ConversationRow | None
) -> bool:
    """Decide whether a conversation stores the text of its next message."""
    if kind == ConversationKind.CHANNEL:
        return conversation is None or conversation.store_text
    return policy is None or policy.store_direct


def purged_before(
    policy: MessagePolicyRow | None, conversation: ConversationRow | None
) -> datetime | None:
    markers = [row.purged_before for row in (policy, conversation) if row is not None]
    return max((value for value in markers if value is not None), default=None)


def storage_state(
    kind: ConversationKind,
    policy: MessagePolicyRow,
    conversation: ConversationRow | None,
    at: datetime | None,
    cutoff: datetime,
    *,
    readable: bool = True,
) -> TextState:
    starts = conversation.save_text_after if conversation is not None else None
    enabled = (
        readable
        and text_enabled(kind, policy, conversation)
        and (starts is None or (at is not None and at > starts))
    )
    return text_policy(
        at, cutoff, enabled=enabled, purged_before=purged_before(policy, conversation)
    )


def admit_text(session: Session, receipt_id: str, delivery: IngestionDelivery) -> None:
    """Keep what one reception says about a message until the projector stores it.

    Text that the conversation does not store never reaches a table.
    """
    message = delivery.observation.message
    if message is None:
        return
    key = message_key(session, delivery.network_id, delivery.observation)
    if key is None:
        return
    id = conversation_id(key)
    policy, retention = lock_text_policy(session, key.network_id)
    conversation = session.get(
        ConversationRow, id, with_for_update={"read": True}, populate_existing=True
    )
    now = utc_now()
    state = storage_state(
        key.kind, policy, conversation, written_at(delivery.observation), retention.cutoff(now)
    )
    session.add(
        MessageInputRow(
            receipt_id=receipt_id,
            conversation_id=id,
            body=message.text if state == TextState.STORED else None,
            reply_to=message.reply_to,
            tapback=message.tapback,
            verified=message.verified,
            created_at=now,
        )
    )


def _ensure_policy(session: Session, network_id: str) -> None:
    session.execute(
        insert(MessagePolicyRow)
        .values(network_id=network_id, store_direct=True, revision=0)
        .on_conflict_do_nothing()
    )


def lock_text_policy(
    session: Session, network_id: str
) -> tuple[MessagePolicyRow, MessageRetentionRow]:
    """Read both policies in one query and serialize storage with policy changes."""
    _ensure_policy(session, network_id)
    policy, retention = session.execute(
        select(MessagePolicyRow, MessageRetentionRow)
        .join(MessageRetentionRow, true())
        .where(MessagePolicyRow.network_id == network_id, MessageRetentionRow.id == 1)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).one()
    return policy, retention


def lock_policy(session: Session, network_id: str, *, change: bool = False) -> MessagePolicyRow:
    """Return the policy of a network under a lock, and create it when it is missing."""
    _ensure_policy(session, network_id)
    return session.scalars(
        select(MessagePolicyRow)
        .where(MessagePolicyRow.network_id == network_id)
        .with_for_update(read=not change)
        .execution_options(populate_existing=True)
    ).one()


def hold_projector(session: Session) -> None:
    """Keep the projector from starting a batch until this transaction ends.

    One batch locks conversations in the order of their packets. Another transaction that
    locks several could otherwise wait for the projector while the projector waits for it.
    """
    session.execute(select(RuntimeState.id).where(RuntimeState.id == 1).with_for_update())


def ensure_conversation(session: Session, key: ConversationKey, at: datetime) -> bool:
    """Create a conversation that is missing, and report whether it was."""
    first, second = key.nodes or (None, None)
    created = session.scalar(
        insert(ConversationRow)
        .values(
            id=conversation_id(key),
            network_id=key.network_id,
            kind=key.kind.value,
            channel=key.channel,
            first_node_id=first,
            second_node_id=second,
            store_text=key.kind == ConversationKind.CHANNEL,
            revision=0,
            created_at=at,
            latest_at=None,
        )
        .on_conflict_do_nothing()
        .returning(ConversationRow.id)
    )
    return created is not None


def ensure_channels(session: Session, now: datetime) -> None:
    """Show each known channel before its first message, so that its storage can be chosen.

    A channel is known from the settings of a connected radio, or from a saved key.
    """
    names = SourceHealthRow.payload["radio_channel_names"]
    radios = session.execute(
        select(SourceConfigurationRow.network_id, names)
        .join(SourceHealthRow, SourceHealthRow.id == SourceConfigurationRow.id)
        .where(SourceConfigurationRow.kind == "direct", func.jsonb_typeof(names) == "object")
    )
    known = {(network, name) for network, found in radios for name in found.values()}
    keys = session.execute(select(ChannelRow.network_id, ChannelRow.name))
    known |= {(network, name) for network, name in keys}
    channels = session.execute(
        select(ConversationRow.network_id, ConversationRow.channel).where(
            ConversationRow.kind == ConversationKind.CHANNEL
        )
    )
    existing = {(network, name) for network, name in channels}
    created = [
        ensure_conversation(session, ConversationKey.for_channel(network, name), now)
        for network, name in sorted(known - existing)
    ]
    if any(created):
        announce_messages(session)


def lock_conversation(session: Session, key: ConversationKey, at: datetime) -> ConversationRow:
    ensure_conversation(session, key, at)
    return session.scalars(
        select(ConversationRow)
        .where(ConversationRow.id == conversation_id(key))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def store_text(session: Session, message: MessageRow, body: str, *, replace: bool = False) -> None:
    message.text_state = TextState.STORED
    session.flush()
    statement = insert(MessageTextRow).values(message_id=message.id, body=body)
    if replace:
        statement = statement.on_conflict_do_update(
            index_elements=[MessageTextRow.message_id], set_={"body": body}
        )
    session.execute(statement)


@dataclass(frozen=True)
class _Content:
    """What a readable copy says about its message, with its text only if that can be stored."""

    body: str | None
    reply_to: int | None
    tapback: bool
    verified: bool


def record_message(
    session: Session, row: ObservationHistoryRow, observation: MeshObservation
) -> None:
    """Add one classified reception to its message, or store a new message."""
    held = session.get(MessageInputRow, row.receipt_id) if row.packet_id != 0 else None
    key = None if row.possible_replay else message_key(session, row.network_id, observation)
    if key is not None and observation.native_sender is not None:
        content = held and _Content(held.body, held.reply_to, held.tapback, held.verified)
        _record(session, row, observation, key, content, utc_now())
    # Deleting earlier would let autoflush lock the input ahead of its conversation.
    if held is not None:
        session.delete(held)


def record_decoded(
    session: Session,
    row: ObservationHistoryRow,
    decoded: MeshObservation,
    provenance: dict[str, Any],
    now: datetime,
) -> bool:
    """Turn a stored packet that a job decoded into a message, or fill in a known one.

    Returns whether the job created the message or supplied its text. Such a message names
    the job, and is never unread.
    """
    if row.possible_replay or row.received_at <= now - MESSAGE_LIFETIME or decoded.message is None:
        return False
    key = message_key(session, row.network_id, decoded)
    if key is None:
        return False
    found = decoded.message
    content = _Content(found.text, found.reply_to, found.tapback, found.verified)
    return _record(session, row, decoded, key, content, now, provenance)


def _record(
    session: Session,
    row: ObservationHistoryRow,
    observation: MeshObservation,
    key: ConversationKey,
    content: _Content | None,
    now: datetime,
    provenance: dict[str, Any] | None = None,
) -> bool:
    """Create the message of one reception, or join it. Report a new message or new text."""
    written = written_at(observation)
    at = written or row.received_at
    if at <= now - MESSAGE_LIFETIME:
        return False
    policy, retention = lock_text_policy(session, row.network_id)
    cutoff = retention.cutoff(now)
    conversation = lock_conversation(session, key, at)
    assert observation.native_sender is not None
    sender = native_id(observation.native_sender)
    outgoing = sender in own_radios(session, row.network_id)
    message = _find(
        session,
        row,
        observation,
        conversation.id,
        sender,
        at,
        cutoff,
        decoded=provenance is not None,
    )
    # Neither a later copy nor a later decoding can move the storage cutoff forward.
    state = storage_state(
        key.kind,
        policy,
        conversation,
        min(at, message.at) if message is not None else at,
        cutoff,
        readable=written is not None,
    )
    if content is not None and state != TextState.STORED:
        content = replace(content, body=None)
    if message is None:
        is_tapback = content is not None and content.tapback
        message = MessageRow(
            id=str(uuid7()),
            conversation_id=conversation.id,
            network_id=row.network_id,
            sender_id=sender,
            packet_id=row.packet_id,
            at=at,
            origin=MessageOrigin.RADIO if provenance is None else MessageOrigin.DECODING,
            outgoing=outgoing,
            counts_as_unread=(
                row.counts_as_traffic and not outgoing and provenance is None and not is_tapback
            ),
            text_state=TextState.UNAVAILABLE if state == TextState.STORED else state,
            fingerprint=observation.fingerprint,
            fingerprint_kind=observation.fingerprint_kind,
            conflicting=False,
            reply_to=content.reply_to if content is not None else None,
            tapback=is_tapback,
            verified=content is not None and content.verified,
            receptions=[_reception(row, observation)],
            decoded_by=provenance,
        )
        session.add(message)
        session.flush()
        if content is not None and content.body is not None:
            store_text(session, message, content.body)
        gained = True
    else:
        before, dates_text = message.at, _dates_text(message, row, observation)
        starts = conversation.save_text_after
        if state in {TextState.DELETED, TextState.EXPIRED} or (starts is not None and at <= starts):
            if message.text_state in FILLABLE_TEXT:
                message.text_state = state
            elif message.text_state == TextState.STORED and dates_text:
                # This copy proves that the stored text is older than it seemed.
                message.text_state = state
                session.execute(
                    delete(MessageTextRow).where(MessageTextRow.message_id == message.id)
                )
        gained = _join(session, message, row, observation, content, decoded=provenance is not None)
        if dates_text:
            # A retained copy can arrive today with an earlier, plausible gateway timestamp.
            message.at = min(message.at, at)
        if message.at < before and not message.tapback:
            # It was perhaps the latest message, and is perhaps not any more.
            session.flush()
            conversation.latest_at = session.scalar(
                select(func.max(MessageRow.at)).where(
                    MessageRow.conversation_id == conversation.id, ~MessageRow.tapback
                )
            )
        if gained:
            message.decoded_by = provenance
            if provenance is not None:
                message.counts_as_unread = False
    if not message.tapback:
        conversation.latest_at = (
            message.at
            if conversation.latest_at is None
            else max(conversation.latest_at, message.at)
        )
    session.info[_CHANGED] = True
    return gained


def _find(
    session: Session,
    row: ObservationHistoryRow,
    observation: MeshObservation,
    conversation: str,
    sender: str,
    at: datetime,
    cutoff: datetime,
    *,
    decoded: bool,
) -> MessageRow | None:
    """Find the message that this reception is a copy of.

    Old copies can still establish the age of deleted or expired text. Live traffic
    follows the packet replay window because a radio can reuse an ID and payload.
    """
    statement = select(MessageRow).where(
        MessageRow.network_id == row.network_id,
        MessageRow.sender_id == sender,
        MessageRow.packet_id == row.packet_id,
        MessageRow.conversation_id == conversation,
    )
    if row.counts_as_traffic and row.payload["ingest_class"] == "live" and not decoded:
        # A copy may arrive without a reliable date. Respect an older expiry or deletion
        # unless comparable fingerprints prove the packet carried something different.
        statement = statement.where(
            or_(
                MessageRow.at.between(at - REPLAY_WINDOW, at + REPLAY_WINDOW),
                and_(
                    or_(
                        MessageRow.fingerprint_kind.is_distinct_from(observation.fingerprint_kind),
                        MessageRow.fingerprint.is_(None),
                        MessageRow.fingerprint == observation.fingerprint,
                    ),
                    or_(
                        MessageRow.at <= cutoff,
                        MessageRow.text_state.in_((TextState.DELETED, TextState.EXPIRED)),
                    ),
                ),
            )
        )
    candidates = session.scalars(
        statement.order_by(
            func.abs(func.extract("epoch", MessageRow.at) - at.timestamp()), MessageRow.id
        ).with_for_update()
    )
    return next(
        (
            item
            for item in candidates
            if not _differs(item, observation) or abs(item.at - at) <= PROPAGATION_WINDOW
        ),
        None,
    )


def _differs(message: MessageRow, observation: MeshObservation) -> bool:
    return (
        message.fingerprint is not None
        and message.fingerprint_kind == observation.fingerprint_kind
        and message.fingerprint != observation.fingerprint
    )


def _heard(message: MessageRow) -> bool:
    return message.origin in {MessageOrigin.RADIO, MessageOrigin.DECODING}


def _dates_text(
    message: MessageRow, row: ObservationHistoryRow, observation: MeshObservation
) -> bool:
    """Whether the time of a copy also applies to the stored text.

    BunnyUI knows when it wrote its own messages. A copy with different text says nothing
    about the stored one, unless it came first and replaces it.
    """
    return _heard(message) and (not _differs(message, observation) or row.received_at < message.at)


def _join(
    session: Session,
    message: MessageRow,
    row: ObservationHistoryRow,
    observation: MeshObservation,
    content: _Content | None,
    *,
    decoded: bool,
) -> bool:
    """Add a copy and report whether it supplied or replaced the stored text."""
    differs = _differs(message, observation)
    replace_body = False
    heard = _heard(message)
    received_first = heard and row.received_at < message.at
    if differs:
        message.conflicting = True
    if message.fingerprint is None or (differs and received_first):
        message.fingerprint = observation.fingerprint
        message.fingerprint_kind = observation.fingerprint_kind
        differs = False
        if content is not None and heard:
            message.reply_to, message.tapback = content.reply_to, content.tapback
            message.verified = content.verified
            replace_body = message.text_state == TextState.STORED
    if not differs and content is not None:
        message.verified = message.verified or content.verified
        if message.reply_to is None:
            message.reply_to, message.tapback = content.reply_to, content.tapback
    if message.tapback:
        message.counts_as_unread = False
    if received_first:
        message.at = row.received_at
    if row.counts_as_traffic and not message.outgoing and not decoded and not message.tapback:
        message.counts_as_unread = True
    if len(message.receptions) < MAX_RECEPTIONS and all(
        item["source_id"] != row.source_id for item in message.receptions
    ):
        message.receptions = [*message.receptions, _reception(row, observation)]
    if (
        not differs
        and content is not None
        and content.body is not None
        and (replace_body or message.text_state in FILLABLE_TEXT)
    ):
        store_text(session, message, content.body, replace=True)
        return True
    return False


def _reception(row: ObservationHistoryRow, observation: MeshObservation) -> dict[str, Any]:
    snr = observation.snr_db
    return {
        "source_id": row.source_id,
        "received_at": row.received_at.isoformat(),
        "via_mqtt": observation.via_mqtt or observation.connection == "mqtt",
        "snr_db": None if snr == 0 and "snr_presence_implicit" in row.notes else snr,
        "rssi_dbm": observation.rssi_dbm,
        "hops_away": observation.hop_start - observation.hop_limit
        if 0 < observation.hop_start >= observation.hop_limit
        else None,
        "ingest_class": row.payload["ingest_class"],
    }
