"""Installation-wide retention for stored message text."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.messages import ConversationKey, TextState
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.message_ingestion import conversation_id
from bunnyui.storage.message_maintenance import sweep_messages
from bunnyui.storage.message_tables import ConversationRow
from sqlalchemy import select

from backend.tests.messages.support import (
    CHANNEL_ID,
    SENTINEL,
    Api,
    conversations,
    hear,
    inputs,
    messages,
    texts,
)
from backend.tests.messages.support import api as api
from backend.tests.rules.bench import BROKER, NETWORK, RADIO_B, RuleBench
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration


def test_new_channel_saves_text_without_an_explicit_choice(bench: RuleBench) -> None:
    hear(bench, project=False)
    assert inputs(bench) == [SENTINEL]
    bench.project()
    (channel,) = conversations(bench)
    assert (channel.store_text, channel.revision) == (True, 0)
    assert messages(bench)[0].text_state == TextState.STORED
    assert texts(bench) == [SENTINEL]


def test_a_copy_from_before_the_upgrade_removes_text_that_came_again(bench: RuleBench) -> None:
    hear(bench, body="Another report")
    upgraded = bench.clock.now
    with bench.session() as session:
        session.get_one(ConversationRow, CHANNEL_ID).save_text_after = upgraded
    bench.clock.advance(60)
    hear(bench, packet_id=9002)
    assert texts(bench)[-1] == SENTINEL
    # Only this copy says when the message was really sent.
    hear(
        bench,
        BROKER,
        packet_id=9002,
        ingest_class="retained",
        reported_at=upgraded - timedelta(minutes=5),
        reported_time_state="plausible",
    )
    old = next(row for row in messages(bench) if row.packet_id == 9002)
    assert old.text_state == TextState.NOT_STORED
    assert SENTINEL not in texts(bench)


@pytest.mark.parametrize("days", [1, 90, 23])
def test_retention_accepts_whole_days_in_range_with_revision_and_audit(api: Api, days: int) -> None:
    assert api.get("/message-retention") == {"days": 30, "revision": 0, "can_edit": True}
    path = "/message-retention"
    value = {"days": days, "revision": 0}
    key = str(uuid4())
    response = api.call("PUT", path, value, key=key)
    assert response.status_code == 200, response.text
    assert response.json() == {"days": days, "revision": 1, "can_edit": True}
    assert api.call("PUT", path, value, key=key).json() == response.json()
    stale = api.call("PUT", path, {"days": 14, "revision": 0})
    assert (stale.status_code, stale.json()["code"]) == (409, "revision_conflict")
    with api.bench.session() as session:
        changes = session.scalars(select(AuditRow).where(AuditRow.action == "message.retention"))
        assert [(row.target_id, row.result) for row in changes] == [("1", f"30 to {days} days")]


@pytest.mark.parametrize("days", [0, 91, 7.5, "14", True])
def test_retention_rejects_out_of_range_and_non_integer_values(api: Api, days: object) -> None:
    assert api.call("PUT", "/message-retention", {"days": days, "revision": 0}).status_code == 422
    assert api.get("/message-retention")["days"] == 30


def test_only_an_administrator_changes_the_retention(api: Api) -> None:
    read = api.credential("messages:read")
    assert api.get("/message-retention", read) == {"days": 30, "revision": 0, "can_edit": False}
    value = {"days": 7, "revision": 0}
    assert api.call("PUT", "/message-retention", value, headers=read).status_code == 403
    admin = api.credential("admin", "messages:read")
    assert api.get("/message-retention", admin) == {"days": 30, "revision": 0, "can_edit": True}
    assert api.call("PUT", "/message-retention", value, headers=admin).status_code == 200
    assert api.get("/message-retention", read) == {"days": 7, "revision": 1, "can_edit": False}


def test_shortening_hides_old_text_before_sweep_and_lengthening_cannot_restore_it(api: Api) -> None:
    bench = api.bench
    hear(bench, body="Old harbor report")
    (old,) = messages(bench)
    bench.clock.advance(8 * 86_400)
    hear(
        bench,
        source=BROKER,
        channel="Fixture cove",
        body="Latest but old",
        packet_id=701,
        received_at=old.at,
        delayed=True,
    )
    cove_id = conversation_id(ConversationKey.for_channel(NETWORK, "Fixture cove"))
    hear(bench, body="New harbor report", packet_id=9002, reply_to=old.packet_id)
    page = f"/conversations/{CHANNEL_ID}/messages"
    assert api.texts(CHANNEL_ID) == ["New harbor report", "Old harbor report"]
    assert api.conversation(cove_id)["latest"]["text"] == "Latest but old"

    shortened = api.call("PUT", "/message-retention", {"days": 7, "revision": 0})
    assert shortened.status_code == 200, shortened.text
    assert texts(bench) == ["Old harbor report", "New harbor report"]
    shown, expired = api.get(page)["messages"]
    assert shown["text"] == "New harbor report"
    assert (expired["text"], expired["text_state"]) == (None, "expired")
    assert (shown["reply_preview"]["text"], shown["reply_preview"]["text_state"]) == (
        None,
        "expired",
    )
    single = api.get(f"{page}?around={old.id}&limit=1")["messages"]
    assert [(item["id"], item["text"]) for item in single] == [(old.id, None)]
    latest = api.conversation(cove_id)["latest"]
    assert (latest["text"], latest["text_state"]) == (None, "expired")
    search = api.call("POST", "/messages/search", {"query": "harbor"}).json()
    assert search["retention_days"] == 7
    assert [hit["message"]["text"] for hit in search["hits"]] == ["New harbor report"]

    hear(
        bench,
        source=BROKER,
        body="Late harbor report",
        packet_id=9003,
        received_at=old.at,
        delayed=True,
    )
    assert messages(bench)[0].text_state == TextState.STORED
    assert (
        next(row for row in messages(bench) if row.packet_id == 9003).text_state
        == TextState.EXPIRED
    )
    longer = api.call("PUT", "/message-retention", {"days": 60, "revision": 1})
    assert longer.status_code == 200, longer.text
    assert api.texts(CHANNEL_ID).count(None) == 2
    with bench.session() as session:
        assert sweep_messages(session, bench.clock.now) >= 2
    assert texts(bench) == [None, None, "New harbor report"]
    hear(bench, source=RADIO_B, packet_id=9001, body="Old harbor report")
    assert texts(bench) == [None, None, "New harbor report"]
