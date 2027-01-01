"""Which received text is stored, which copies are one message, and what stays deleted."""

from datetime import timedelta
from itertools import permutations

import pytest
from bunnyui.domain.ingestion import NodeClaim
from bunnyui.domain.messages import INPUT_LIFETIME, MESSAGE_LIFETIME, TEXT_LIFETIME, TextState
from bunnyui.storage.cached_snapshots import SYNTHETIC_CACHE_NOTE
from bunnyui.storage.ingest_tables import IngestionReceiptRow, WorkQuarantineRow
from bunnyui.storage.ingestion_maintenance import STORAGE_LIMIT
from bunnyui.storage.message_ingestion import (
    conversation_id,
    ensure_conversation,
    lock_conversation,
    lock_policy,
)
from bunnyui.storage.message_maintenance import sweep_messages
from bunnyui.storage.message_tables import ConversationRow, MessageRow, MessageTextRow
from bunnyui.storage.models import UIEvent
from sqlalchemy import delete, select

from backend.tests.messages.support import (
    KEY,
    SENTINEL,
    conversations,
    direct_key,
    hear,
    inputs,
    messages,
    store_channel,
    tables_with,
    texts,
)
from backend.tests.retention.support import set_floors
from backend.tests.rules.bench import (
    BROKER,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration


def test_opted_out_channel_text_reaches_no_table(bench: RuleBench) -> None:
    store_channel(bench, enabled=False)
    hear(bench, project=False)
    assert inputs(bench) == [None]
    assert tables_with(bench, SENTINEL) == set()
    bench.project()
    (message,) = messages(bench)
    assert message.text_state == TextState.NOT_STORED and message.counts_as_unread
    assert tables_with(bench, SENTINEL) == set()

    store_channel(bench)
    hear(bench, packet_id=9002)
    assert texts(bench) == [None, SENTINEL]
    assert tables_with(bench, SENTINEL) == {"message_text"}
    assert inputs(bench) == []


def test_text_that_waits_is_dropped_when_storage_turns_off(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench, project=False)
    assert inputs(bench) == [SENTINEL]
    store_channel(bench, enabled=False)
    bench.project()
    assert texts(bench) == [None]
    assert tables_with(bench, SENTINEL) == set()


def test_direct_messages_of_own_radios_are_stored_from_the_start(bench: RuleBench) -> None:
    radio = RADIO_NODES[RADIO_A]
    hear(bench, direct_to=radio, verified=True)
    # The answer of the radio's own user, as the broker reports it.
    hear(bench, BROKER, sender=radio, direct_to=SENDER, packet_id=9002, body="An answer")
    received, sent = messages(bench, direct_key())
    assert texts(bench, direct_key()) == [SENTINEL, "An answer"]
    assert (received.outgoing, received.counts_as_unread, received.verified) == (False, True, True)
    assert (sent.outgoing, sent.counts_as_unread, sent.verified) == (True, False, False)
    # Two other nodes on a readable channel keep their packet metadata only.
    hear(bench, BROKER, direct_to=SENDER + 1, packet_id=9003, body="Not for this owner")
    assert len(conversations(bench)) == 1
    assert tables_with(bench, "Not for this owner") == set()


def test_a_network_can_stop_storing_direct_messages(bench: RuleBench) -> None:
    bench.edit(lambda session: setattr(lock_policy(session, NETWORK), "store_direct", False))
    hear(bench, direct_to=RADIO_NODES[RADIO_A])
    assert [item.text_state for item in messages(bench, direct_key())] == [TextState.NOT_STORED]
    assert tables_with(bench, SENTINEL) == set()


@pytest.mark.parametrize("order", list(permutations(range(4))))
def test_copies_from_several_sources_are_one_message(
    bench: RuleBench, order: tuple[int, ...]
) -> None:
    store_channel(bench)
    bench.add_broker("broker-two")
    start = bench.clock.now - timedelta(minutes=5)
    sources = (RADIO_A, RADIO_B, BROKER, "broker-two")
    for index in order:
        hear(bench, sources[index], received_at=start + timedelta(seconds=index))
    (message,) = messages(bench)
    assert texts(bench) == [SENTINEL]
    assert message.at == start and not message.conflicting
    assert {item["source_id"] for item in message.receptions} == set(sources)


def test_retained_and_replayed_packets_never_count_as_unread(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench, BROKER, ingest_class="retained")
    (message,) = messages(bench)
    assert not message.counts_as_unread
    # The live packet then arrives.
    hear(bench)
    (message,) = messages(bench)
    assert message.counts_as_unread
    bench.clock.advance(3600)
    hear(bench)
    assert len(messages(bench)) == 1


def test_a_forged_copy_is_reported_and_does_not_replace_the_text(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench, body="The first text")
    bench.clock.advance(5)
    hear(bench, RADIO_B, body="Another text", payload="forged")
    (message,) = messages(bench)
    assert message.conflicting and texts(bench) == ["The first text"]
    # The same packet ID a day later is another message.
    bench.clock.advance(86_500)
    hear(bench, RADIO_B, body="A later text", payload="later")
    assert texts(bench) == ["The first text", "A later text"]


def test_identical_text_with_a_reused_packet_id_is_new_after_the_replay_window(
    bench: RuleBench,
) -> None:
    store_channel(bench)
    hear(bench)
    bench.clock.advance(86_500)
    hear(bench)
    assert texts(bench) == [SENTINEL, SENTINEL]
    assert all(message.counts_as_unread for message in messages(bench))


def test_a_copy_that_was_received_first_replaces_another_text(bench: RuleBench) -> None:
    store_channel(bench)
    received = bench.clock.now
    hear(bench, body="Another text", payload="forged")
    earlier = received - timedelta(seconds=5)
    hear(bench, RADIO_B, body="The first text", received_at=earlier, delayed=True)
    (message,) = messages(bench)
    assert message.conflicting and texts(bench) == ["The first text"]


def test_one_packet_id_in_two_conversations_is_two_messages(bench: RuleBench) -> None:
    store_channel(bench, enabled=False)
    hear(bench)
    hear(bench, direct_to=RADIO_NODES[RADIO_A])
    # The channel stores nothing, although the other conversation knows the same words.
    assert (texts(bench), texts(bench, direct_key())) == ([None], [SENTINEL])
    assert not any(row.conflicting for row in messages(bench) + messages(bench, direct_key()))


def test_a_message_without_its_text_says_so_until_a_copy_has_it(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench, body=None)
    assert [item.text_state for item in messages(bench)] == [TextState.UNAVAILABLE]
    bench.clock.advance(2)
    hear(bench, RADIO_B)
    assert [item.text_state for item in messages(bench)] == [TextState.STORED]
    assert texts(bench) == [SENTINEL]


@pytest.mark.parametrize("sweep", [True, False])
@pytest.mark.parametrize("enabled", [True, False])
def test_a_late_copy_cannot_supply_expired_text(
    bench: RuleBench, sweep: bool, enabled: bool
) -> None:
    store_channel(bench, enabled=enabled)
    hear(bench, body=None)
    state = TextState.UNAVAILABLE if enabled else TextState.NOT_STORED
    assert messages(bench)[0].text_state == state
    store_channel(bench)
    bench.clock.advance(TEXT_LIFETIME.total_seconds())
    if sweep:
        with bench.session() as session:
            sweep_messages(session, bench.clock.now)
        assert messages(bench)[0].text_state == TextState.EXPIRED
    hear(bench, BROKER)
    (message,) = messages(bench)
    assert message.text_state == TextState.EXPIRED and len(message.receptions) == 2
    assert tables_with(bench, SENTINEL) == set()


def test_a_waiting_input_expires_after_24_hours(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench, project=False)
    cutoff = bench.clock.now + INPUT_LIFETIME
    with bench.session() as session:
        sweep_messages(session, cutoff - timedelta(seconds=1))
    assert inputs(bench) == [SENTINEL]
    with bench.session() as session:
        sweep_messages(session, cutoff)
    assert inputs(bench) == []
    bench.project()
    assert messages(bench)[0].text_state == TextState.UNAVAILABLE
    assert tables_with(bench, SENTINEL) == set()


@pytest.mark.parametrize("reason", ["late_beyond_window", STORAGE_LIMIT, "quarantined"])
def test_dropped_inputs_leave_no_message_or_rule_text(bench: RuleBench, reason: str) -> None:
    store_channel(bench)
    bench.enable()
    hear(bench, project=False)
    assert inputs(bench) == [SENTINEL] and bench.stored_text() == 1
    if reason == "late_beyond_window":
        set_floors(bench.database, late_floor=bench.clock.now + timedelta(seconds=1))
    else:
        with bench.session() as session:
            row = session.scalars(
                select(IngestionReceiptRow).where(IngestionReceiptRow.projected_at.is_(None))
            ).one()
            if reason == STORAGE_LIMIT:
                row.retention_state = STORAGE_LIMIT
            else:
                row.payload = {}
    bench.project()
    if reason == "quarantined":
        assert bench.count(WorkQuarantineRow) == 1
    else:
        assert bench.count(IngestionReceiptRow, IngestionReceiptRow.drop_reason == reason) == 1
    assert inputs(bench) == [] and bench.stored_text() == 0
    assert messages(bench) == [] and tables_with(bench, SENTINEL) == set()


def test_an_unchanged_cached_receipt_discards_its_message_input(bench: RuleBench) -> None:
    store_channel(bench)
    for packet_id in (9001, 9002):
        hear(
            bench,
            packet_id=packet_id,
            ingest_class="device_cache",
            notes=(SYNTHETIC_CACHE_NOTE,),
            node_claim=NodeClaim(SENDER, "Fictional", "F"),
        )
        bench.clock.advance(1)
    assert [item.packet_id for item in messages(bench)] == [9001]
    assert inputs(bench) == []


def test_deleted_text_does_not_return_with_a_late_copy(bench: RuleBench) -> None:
    store_channel(bench)
    received = bench.clock.now
    hear(bench)

    def remove(session: object) -> None:
        session.execute(delete(MessageTextRow))  # type: ignore[attr-defined]
        for item in session.scalars(select(MessageRow)):  # type: ignore[attr-defined]
            item.text_state = TextState.DELETED

    bench.edit(remove)
    bench.clock.advance(60)
    hear(bench, RADIO_B, received_at=received + timedelta(seconds=3), delayed=True)
    (message,) = messages(bench)
    assert message.text_state == TextState.DELETED and len(message.receptions) == 2
    assert tables_with(bench, SENTINEL) == set()


@pytest.mark.parametrize("scope", ["conversation", "network"])
def test_a_deletion_also_covers_messages_that_were_not_stored_yet(
    bench: RuleBench, scope: str
) -> None:
    store_channel(bench)
    received = bench.clock.now
    bench.clock.advance(60)

    def purge(session: object) -> None:
        row = (
            lock_conversation(session, KEY, received)  # type: ignore[arg-type]
            if scope == "conversation"
            else lock_policy(session, NETWORK, change=True)  # type: ignore[arg-type]
        )
        row.purged_before = bench.clock.now

    bench.edit(purge)
    # A spool sends it after the outage, with the text that its process still remembered.
    hear(bench, received_at=received, delayed=True)
    assert texts(bench) == [None]
    assert tables_with(bench, SENTINEL) == set()
    bench.clock.advance(1)
    hear(bench, packet_id=9002, body="A new text")
    assert texts(bench) == [None, "A new text"]


def test_text_expires_after_30_days_and_metadata_after_90(bench: RuleBench) -> None:
    store_channel(bench)
    hear(bench)
    hear(bench, direct_to=RADIO_NODES[RADIO_A], packet_id=9002)
    received = bench.clock.now

    def sweep() -> None:
        with bench.session() as session:
            sweep_messages(session, bench.clock.now)

    bench.clock.now = received + TEXT_LIFETIME - timedelta(seconds=1)
    sweep()
    assert texts(bench) == [SENTINEL]
    bench.clock.now = received + TEXT_LIFETIME
    sweep()
    assert [item.text_state for item in messages(bench)] == [TextState.EXPIRED]
    assert tables_with(bench, SENTINEL) == set()
    hear(bench, RADIO_B, received_at=received + timedelta(seconds=1), delayed=True)
    assert tables_with(bench, SENTINEL) == set() and len(messages(bench)) == 1
    bench.clock.now = received + MESSAGE_LIFETIME + timedelta(seconds=1)
    sweep()
    assert messages(bench) == [] and messages(bench, direct_key()) == []
    # The channel keeps the choice of its administrator. The direct conversation is gone.
    assert [item.channel for item in conversations(bench)] == ["Fictional"]


def test_the_event_of_a_message_names_nothing(bench: RuleBench) -> None:
    hear(bench, direct_to=RADIO_NODES[RADIO_A])
    with bench.session() as session:
        events = [
            (item.kind, item.payload)
            for item in session.scalars(select(UIEvent))
            if item.kind == "messages.changed"
        ]
    assert events == [("messages.changed", {})]


def test_an_idle_channel_keeps_its_disabled_storage_setting(bench: RuleBench) -> None:
    store_channel(bench, enabled=False)
    with bench.session() as session:
        lock_conversation(session, KEY, bench.clock.now).revision = 4
    with bench.session() as session:
        sweep_messages(session, bench.clock.now + MESSAGE_LIFETIME + timedelta(days=1))
    (channel,) = conversations(bench)
    assert not channel.store_text and channel.revision == 4


def test_incoming_tapback_and_late_tapback_join_never_mark_unread_or_advance_latest_at(
    bench: RuleBench,
) -> None:
    store_channel(bench)
    t_real = bench.clock.now
    hear(bench, packet_id=9001, body="Real message", received_at=t_real)
    bench.clock.advance(60)
    t_tap = bench.clock.now
    hear(bench, packet_id=9002, body="👍", reply_to=9001, tapback=True, received_at=t_tap)
    rows = messages(bench)
    assert len(rows) == 2
    assert rows[0].counts_as_unread is True
    assert rows[1].tapback is True and rows[1].counts_as_unread is False
    with bench.session() as session:
        conv = session.get(ConversationRow, conversation_id(KEY))
        assert conv is not None and conv.latest_at == t_real

    # A packet first arrives without readable content, then a second source joins it as a tapback.
    bench.clock.advance(60)
    t_late = bench.clock.now
    hear(bench, packet_id=9003, body=None, received_at=t_late)
    hear(
        bench,
        RADIO_B,
        packet_id=9003,
        body="🔥",
        reply_to=9001,
        tapback=True,
        received_at=t_late + timedelta(seconds=1),
    )
    rows = messages(bench)
    joined = next(item for item in rows if item.packet_id == 9003)
    assert joined.tapback is True and joined.counts_as_unread is False


def test_empty_direct_conversation_expires_after_90_days_using_created_at(
    bench: RuleBench,
) -> None:
    opened_at = bench.clock.now
    key = direct_key()
    bench.edit(lambda session: ensure_conversation(session, key, opened_at))
    with bench.session() as session:
        row = session.get(ConversationRow, conversation_id(key))
        assert row is not None and row.latest_at is None and row.created_at == opened_at
    with bench.session() as session:
        sweep_messages(session, opened_at + MESSAGE_LIFETIME - timedelta(seconds=1))
    assert len(conversations(bench)) == 1
    with bench.session() as session:
        sweep_messages(session, opened_at + MESSAGE_LIFETIME + timedelta(seconds=1))
    assert conversations(bench) == []
