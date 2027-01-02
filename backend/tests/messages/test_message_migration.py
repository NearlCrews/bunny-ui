"""Migrations on a populated database: lossless upgrades, downgrades, and re-upgrades."""

from datetime import timedelta

import pytest
from bunnyui.domain.messages import TEXT_LIFETIME, ConversationKey
from bunnyui.storage.message_ingestion import conversation_id, ensure_conversation
from bunnyui.storage.message_paging import list_conversations
from bunnyui.storage.message_tables import (
    TABLE_NAMES,
    ConversationRow,
    MessageReadRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState, UIEvent
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from backend.tests.evidence.support import downgrade
from backend.tests.messages.support import (
    CHANNEL_ID,
    KEY,
    Api,
    direct_key,
    hear,
    messages,
    store_channel,
    texts,
)
from backend.tests.messages.support import api as api
from backend.tests.rules.bench import BROKER, NETWORK, RADIO_A, RADIO_B, RADIO_NODES, RuleBench
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration
BEFORE = "20261224_17"
BEFORE_UPGRADE = "20261231_32"


def tables(bench: RuleBench) -> set[str]:
    with bench.session() as session:
        return set(
            session.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )
        )


def test_stored_text_prevents_the_downgrade(bench: RuleBench) -> None:
    hear(bench, direct_to=RADIO_NODES[RADIO_A])
    with pytest.raises(RuntimeError, match="stored message text prevents"):
        downgrade(bench.database, BEFORE)
    assert bench.database.schema_ready()
    assert bench.scalar(select(func.count()).select_from(MessageTextRow)) == 1


def test_a_database_without_text_goes_back_and_forward(bench: RuleBench) -> None:
    hear(bench)
    hear(bench, direct_to=RADIO_NODES[RADIO_A], packet_id=9002)
    bench.edit(lambda session: session.execute(delete(MessageTextRow)) and None)
    # A value that the earlier code would refuse to read.
    bench.observe(
        text=None,
        port=None,
        packet_type="encrypted",
        decode_state="encrypted_no_matching_key",
        ciphertext=b"fictional",
        channel_hash=7,
    )
    bench.project()
    history = bench.scalar(text("SELECT count(*) FROM observation_history"))
    downgrade(bench.database, BEFORE)
    assert not set(TABLE_NAMES) & tables(bench)
    kept = text("SELECT count(*) FROM observation_history WHERE payload ? 'channel_hash'")
    assert bench.scalar(kept) == 0
    migrate(bench.database)
    assert bench.database.schema_ready()
    assert bench.scalar(text("SELECT count(*) FROM observation_history")) == history
    # Messages from before the upgrade had no stored text, so the history starts empty.
    assert messages(bench) == []
    store_channel(bench, key=KEY)
    hear(bench, packet_id=9003, body="After the upgrade")
    assert texts(bench) == ["After the upgrade"]


def test_the_downgrade_leaves_nothing_that_the_earlier_code_cannot_read(api: Api) -> None:
    bench = api.bench
    store_channel(bench, enabled=False)
    hear(bench)
    health = {"generation": 1, "health": {"state": "connected", "radio_channel_names": {"0": "x"}}}

    def report(session: Session) -> None:
        queue_work(session, "mqtt.source.health", health, "waiting-report")

    bench.edit(report)
    downgrade(bench.database, BEFORE)
    names = (
        "SELECT count(*) FROM source_health_projection WHERE payload ? 'radio_channel_names'",
        "SELECT count(*) FROM committed_work WHERE payload -> 'health' ? 'radio_channel_names'",
        "SELECT count(*) FROM committed_work WHERE kind = 'messages.changed'",
    )
    assert [bench.scalar(text(query)) for query in names] == [0, 0, 0]
    assert bench.scalar(text("SELECT count(*) FROM source_health_projection")) > 0
    migrate(bench.database)


def test_a_message_from_the_browser_prevents_the_downgrade(api: Api) -> None:
    value = {"source_id": RADIO_A, "text": "Not stored", "epoch": api.bench.epoch}
    store_channel(api.bench, enabled=False)
    hear(api.bench)
    sent = api.call("POST", f"/conversations/{CHANNEL_ID}/messages", value)
    assert sent.status_code == 202, sent.text
    with pytest.raises(RuntimeError, match="sent from the browser prevent"):
        downgrade(api.bench.database, BEFORE)
    assert api.bench.database.schema_ready()


def test_upgrade_33_clears_existing_tapback_unread_and_nulls_empty_latest_at(
    bench: RuleBench,
) -> None:
    downgrade(bench.database, BEFORE_UPGRADE)
    t_msg = bench.clock.now - timedelta(minutes=10)
    t_tap = bench.clock.now - timedelta(minutes=5)
    t_empty = bench.clock.now - timedelta(minutes=1)
    empty_key = ConversationKey.for_channel(NETWORK, "EmptyChannel")
    empty_id = conversation_id(empty_key)

    def seed_v32(session: Session) -> None:
        session.execute(
            text(
                "INSERT INTO conversation "
                "(id, network_id, kind, channel, store_text, revision, latest_at) VALUES "
                "(:cid, :net, 'channel', 'Fictional', true, 1, :t_tap), "
                "(:eid, :net, 'channel', 'EmptyChannel', false, 0, :t_empty)"
            ),
            {
                "cid": CHANNEL_ID,
                "eid": empty_id,
                "net": NETWORK,
                "t_tap": t_tap,
                "t_empty": t_empty,
            },
        )
        session.execute(
            text(
                "INSERT INTO message "
                "(id, conversation_id, network_id, sender_id, packet_id, at, origin, outgoing, "
                "counts_as_unread, text_state, conflicting, reply_to, tapback, verified, "
                "receptions) "
                "VALUES "
                "('msg-real', :cid, :net, '!00001001', 9001, :t_msg, 'radio', false, "
                "true, 'stored', false, NULL, false, false, '[]'::jsonb), "
                "('msg-tap', :cid, :net, '!00001001', 9002, :t_tap, 'radio', false, "
                "true, 'stored', false, 9001, true, false, '[]'::jsonb)"
            ),
            {"cid": CHANNEL_ID, "net": NETWORK, "t_msg": t_msg, "t_tap": t_tap},
        )
        session.execute(
            text(
                "INSERT INTO message_text (message_id, body) VALUES "
                "('msg-real', 'Hello'), ('msg-tap', '👍')"
            )
        )
        epoch = session.scalar(text("SELECT epoch FROM runtime_state WHERE id = 1"))
        session.execute(
            text(
                "INSERT INTO ui_event "
                "(epoch, sequence, kind, permission_scope, occurred_at, payload) "
                "VALUES (:epoch, 7, 'messages.changed', 'observe:read', :at, '{}'::jsonb)"
            ),
            {"epoch": epoch, "at": t_empty},
        )

    bench.edit(seed_v32)
    migrate(bench.database)
    assert bench.database.schema_ready()

    with bench.session() as session:
        tap = session.get(MessageRow, "msg-tap")
        real = session.get(MessageRow, "msg-real")
        assert tap is not None and real is not None
        assert tap.counts_as_unread is False
        assert real.counts_as_unread is True

        active = session.get(ConversationRow, CHANNEL_ID)
        empty = session.get(ConversationRow, empty_id)
        assert active is not None and empty is not None
        assert active.latest_at == t_msg
        assert active.created_at == t_tap
        assert empty.latest_at is None
        assert empty.created_at == t_empty

        state = session.get(RuntimeState, 1)
        assert state is not None and state.messages_sequence == 7

        listed = list_conversations(session, "owner", bench.clock.now - TEXT_LIFETIME)
        ids = [item.id for item in listed.conversations]
        assert ids == [CHANNEL_ID, empty_id]
        assert listed.conversations[0].unread == 1
        assert listed.conversations[0].latest_at == t_msg
        assert listed.conversations[1].latest_at is None


def test_downgrade_33_restores_non_null_latest_at_and_reupgrades(bench: RuleBench) -> None:
    store_channel(bench)
    t_msg = bench.clock.now
    hear(bench, body="Hello", received_at=t_msg)
    bench.clock.advance(60)
    hear(bench, packet_id=9002, body="👍", reply_to=9001, tapback=True)
    empty_channel = ConversationKey.for_channel(NETWORK, "Quiet")
    empty_direct = direct_key()
    t_empty = bench.clock.now

    def add_empty(session: Session) -> None:
        ensure_conversation(session, empty_channel, t_empty)
        ensure_conversation(session, empty_direct, t_empty)

    bench.edit(add_empty)
    downgrade(bench.database, BEFORE_UPGRADE)

    with bench.session() as session:
        null_count = session.scalar(
            text("SELECT count(*) FROM conversation WHERE latest_at IS NULL")
        )
        assert null_count == 0
        cols = set(
            session.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'conversation'"
                )
            )
        )
        assert "created_at" not in cols
        indexes = set(
            session.scalars(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )
        )
        assert "ix_message_tapbacks" not in indexes
        rt_cols = set(
            session.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'runtime_state'"
                )
            )
        )
        assert "messages_sequence" not in rt_cols

    migrate(bench.database)
    assert bench.database.schema_ready()
    with bench.session() as session:
        active = session.get(ConversationRow, CHANNEL_ID)
        quiet = session.get(ConversationRow, conversation_id(empty_channel))
        direct = session.get(ConversationRow, conversation_id(empty_direct))
        assert active is not None and active.latest_at == t_msg
        assert quiet is not None and quiet.latest_at is None and quiet.created_at == t_empty
        assert direct is not None and direct.latest_at is None and direct.created_at == t_empty
        event_count = session.scalar(
            select(func.count()).select_from(UIEvent).where(UIEvent.kind == "messages.changed")
        )
        assert event_count is not None and event_count >= 1


def test_upgrade_34_enables_only_unchosen_channels_and_keeps_existing_text(
    bench: RuleBench,
) -> None:
    previous = "20261231_33"
    opted_in = ConversationKey.for_channel(NETWORK, "Fictional lighthouse")
    opted_out = ConversationKey.for_channel(NETWORK, "Fictional buoy")
    store_channel(bench, enabled=False)
    hear(bench)
    store_channel(bench, key=opted_in)
    hear(bench, channel=opted_in.channel, packet_id=9901, body="Existing lighthouse text")
    hear(bench, direct_to=RADIO_NODES[RADIO_A], packet_id=9902, body="Existing direct text")
    store_channel(bench, key=opted_out, enabled=False)
    with bench.session() as session:
        session.get_one(ConversationRow, conversation_id(opted_in)).revision = 3
        session.get_one(ConversationRow, conversation_id(opted_out)).revision = 2

    downgrade(bench.database, previous)
    assert bench.scalar(select(func.count()).select_from(MessageTextRow)) == 2
    migrate(bench.database)

    with bench.session() as session:
        for key, expected in (
            (KEY, (True, 0)),
            (opted_in, (True, 3)),
            (opted_out, (False, 2)),
            (direct_key(), (False, 0)),
        ):
            row = session.get_one(ConversationRow, conversation_id(key))
            assert (row.store_text, row.revision) == expected
        assert session.execute(text("SELECT days, revision FROM message_retention")).one() == (
            30,
            0,
        )
    assert texts(bench) == [None]
    assert texts(bench, opted_in) == ["Existing lighthouse text"]
    assert texts(bench, direct_key()) == ["Existing direct text"]

    # A copy of a packet that arrived before storage was enabled cannot fill in its text.
    bench.clock.advance(60)
    hear(bench, source=RADIO_B, received_at=messages(bench)[0].at, delayed=True)
    assert texts(bench) == [None]
    hear(bench, packet_id=9903, body="New channel text")
    assert texts(bench) == [None, "New channel text"]


def test_upgrade_37_starts_the_review_of_replies_at_the_newest_message(bench: RuleBench) -> None:
    own, quiet = RADIO_NODES[RADIO_A], ConversationKey.for_channel(NETWORK, "Fictional pier")
    for key in (KEY, quiet):
        store_channel(bench, key=key)
        hear(bench, BROKER, sender=own, channel=key.channel, packet_id=9910, body="Mine")
        hear(bench, channel=key.channel, packet_id=9911, body="Old answer", reply_to=9910)
    first = messages(bench)[0]
    read = {"account_id": "credential:one", "sequence": first.sequence}
    bench.edit(lambda session: session.add(MessageReadRow(conversation_id=CHANNEL_ID, **read)))
    downgrade(bench.database, "20270101_36")
    migrate(bench.database)
    assert bench.database.schema_ready()

    def found(account: str) -> dict[str | None, tuple[int, int]]:
        with bench.session() as session:
            listed = list_conversations(session, account, bench.clock.now - TEXT_LIFETIME)
        return {
            item.channel: (item.unread, item.replies_to_you.count) for item in listed.conversations
        }

    # Nobody opened the quiet channel. Its old answers are still unread, and no news.
    assert found("owner") == {KEY.channel: (1, 0), quiet.channel: (1, 0)}
    assert found("credential:one") == {KEY.channel: (1, 0), quiet.channel: (1, 0)}
    hear(bench, channel=quiet.channel, packet_id=9912, body="New answer", reply_to=9910)
    assert found("owner") == {KEY.channel: (1, 0), quiet.channel: (2, 1)}
    # An account that comes later starts with everything that is saved, as for unread messages.
    assert found("credential:two") == {KEY.channel: (1, 1), quiet.channel: (2, 2)}
