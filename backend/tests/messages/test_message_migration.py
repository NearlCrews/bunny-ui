"""Revision 18 on a populated database: a lossless upgrade and a refused downgrade."""

import pytest
from bunnyui.storage.message_tables import TABLE_NAMES, MessageTextRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from backend.tests.evidence.support import downgrade
from backend.tests.messages.support import (
    CHANNEL_ID,
    KEY,
    Api,
    hear,
    messages,
    store_channel,
    texts,
)
from backend.tests.messages.support import api as api
from backend.tests.rules.bench import RADIO_A, RADIO_NODES, RuleBench
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration
BEFORE = "20261224_17"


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
    hear(api.bench)
    sent = api.call("POST", f"/conversations/{CHANNEL_ID}/messages", value)
    assert sent.status_code == 202, sent.text
    with pytest.raises(RuntimeError, match="sent from the browser prevent"):
        downgrade(api.bench.database, BEFORE)
    assert api.bench.database.schema_ready()
