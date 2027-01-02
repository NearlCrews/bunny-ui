"""Who may read, count, and delete messages through the HTTP API."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import combinations, pairwise
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import NodeClaim
from bunnyui.domain.message_views import MAX_UNREAD
from bunnyui.domain.messages import ConversationKey, TextState
from bunnyui.runtime.message_worker import MessageWorker
from bunnyui.storage import message_views
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.message_tables import MessageReadRow, MessageRow
from sqlalchemy import delete, select

from backend.tests.messages.support import (
    CHANNEL_ID,
    DIRECT_ID,
    SENTINEL,
    Api,
    direct_key,
    hear,
    inputs,
    messages,
    node,
    store_channel,
    tables_with,
    texts,
)
from backend.tests.messages.support import api as api
from backend.tests.rules.bench import (
    BROKER,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    SENDER_ID,
)
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration
SCOPES = ("observe:read", "messages:read", "messages:send", "radio:command", "admin")


def routes(message_id: str) -> list[tuple[str, str, Any, set[str]]]:
    """Name every route with a valid request and the permissions that it needs."""
    read, change = {"messages:read"}, {"messages:read", "admin"}
    opened = {"source_id": RADIO_A, "node_id": SENDER_ID}
    return [
        ("GET", "/conversations", None, read),
        ("POST", "/conversations", opened, {"messages:read", "messages:send"}),
        ("GET", f"/conversations/{CHANNEL_ID}/messages", None, read),
        (
            "GET",
            f"/conversations/{CHANNEL_ID}/senders",
            None,
            {"messages:read", "messages:send"},
        ),
        (
            "POST",
            f"/conversations/{CHANNEL_ID}/messages",
            {"source_id": RADIO_A, "text": "x", "epoch": str(uuid4())},
            {"messages:read", "messages:send"},
        ),
        ("PUT", f"/conversations/{CHANNEL_ID}/read", {"sequence": 1}, read),
        ("PUT", "/conversations/read", {"up_to_sequence": 1}, read),
        ("POST", "/messages/search", {"query": "x"}, read),
        (
            "PUT",
            f"/conversations/{CHANNEL_ID}/storage",
            {"revision": 0, "stores_text": True},
            change,
        ),
        ("PUT", f"/message-policies/{NETWORK}", {"revision": 0, "store_direct": True}, change),
        ("DELETE", f"/messages/{message_id}/text", None, change),
        ("DELETE", f"/conversations/{CHANNEL_ID}/text", None, change),
        ("DELETE", "/message-text", None, change),
    ]


def test_every_route_needs_exactly_its_permissions(api: Api) -> None:
    api.bench.introduce(SENDER)
    hear(api.bench)
    (message,) = messages(api.bench)
    credentials = {
        scopes: api.credential(*scopes)
        for size in (1, 2, len(SCOPES) - 1)
        for scopes in combinations(SCOPES, size)
    }
    for method, path, value, needed in routes(message.id):
        for scopes, headers in credentials.items():
            response = api.call(method, path, value, headers)
            if needed <= set(scopes):
                # A changed revision is a conflict, which only an allowed caller learns.
                assert response.status_code in {200, 204, 409}, (path, scopes, response.text)
            else:
                assert response.status_code == 403, (path, scopes)
                assert SENTINEL not in response.text
        assert api.client.cookies, path


def test_no_response_without_permission_names_a_conversation(api: Api) -> None:
    hear(api.bench, direct_to=RADIO_NODES[RADIO_A])
    headers = api.credential("observe:read", "admin", "radio:command", "messages:send")
    for path in ("/conversations", f"/conversations/{DIRECT_ID}/messages", "/snapshot"):
        response = api.call("GET", path, headers=headers)
        assert SENTINEL not in response.text and DIRECT_ID not in response.text


def test_a_conversation_shows_messages_with_their_sources(api: Api) -> None:
    api.bench.introduce(SENDER)
    store_channel(api.bench)
    hear(api.bench, received_at=api.bench.clock.now, snr_db=5.5)
    hear(api.bench, RADIO_B, received_at=api.bench.clock.now)
    hear(api.bench, packet_id=9002, body="an answer", reply_to=9001)
    page = api.get(f"/conversations/{CHANNEL_ID}/messages")
    answer, first = page["messages"]
    assert (first["text"], first["text_state"]) == (SENTINEL, "stored")
    assert {item["source_id"] for item in first["receptions"]} == {RADIO_A, RADIO_B}
    assert first["sender"]["native_id"] == node(SENDER) and first["sender"]["name"]
    assert (answer["answers_packet"], answer["reply_to"]) == (True, first["id"])
    assert first["delivery"] is None and first["decoding"] is None
    assert page["conversation"]["unread"] == 2 and page["next_before"] is None


def test_the_list_shows_the_newest_message_of_each_conversation(api: Api) -> None:
    api.bench.introduce(SENDER)
    hear(api.bench)
    latest = api.conversation(CHANNEL_ID)["latest"]
    assert (latest["text"], latest["text_state"]) == (SENTINEL, "stored")
    store_channel(api.bench)
    hear(api.bench, packet_id=9002, body="the newest")
    # A reaction is no message to read in a list.
    hear(api.bench, packet_id=9003, body="\N{THUMBS UP SIGN}", reply_to=9002, tapback=True)
    latest = api.conversation(CHANNEL_ID)["latest"]
    assert (latest["text"], latest["text_state"]) == ("the newest", "stored")
    assert latest["outgoing"] is False and latest["sender"]["native_id"] == node(SENDER)
    assert latest["origin"] == "radio"
    page = api.get(f"/conversations/{CHANNEL_ID}/messages")
    assert page["conversation"]["latest"] == latest
    assert api.call("DELETE", f"/conversations/{CHANNEL_ID}/text").status_code == 204
    latest = api.conversation(CHANNEL_ID)["latest"]
    assert (latest["text"], latest["text_state"]) == (None, "deleted")


def test_a_conversation_without_a_message_has_no_newest_one(api: Api) -> None:
    store_channel(api.bench)
    found = api.conversation(CHANNEL_ID)
    assert (found["latest"], found["latest_at"], found["everyone"]) == (None, None, False)


def test_only_one_channel_of_a_network_is_for_everyone_nearby(api: Api) -> None:
    def everyone() -> set[str]:
        return {
            item["channel"]
            for item in api.get("/conversations")["conversations"]
            if item["everyone"]
        }

    store_channel(api.bench)
    store_channel(api.bench, key=ConversationKey.for_channel(NETWORK, "LongFast"))
    assert everyone() == {"LongFast"}
    store_channel(api.bench, key=ConversationKey.for_channel(NETWORK, "MediumFast"))
    assert everyone() == set()


def test_pages_continue_without_a_gap_or_a_repeat(api: Api) -> None:
    store_channel(api.bench)
    for index in range(5):
        hear(api.bench, packet_id=9100 + index, body=f"text {index}")
    seen: list[str] = []
    before = ""
    while True:
        page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=2{before}")
        seen += [item["text"] for item in page["messages"]]
        if page["next_before"] is None:
            break
        before = f"&before={page['next_before']}"
    assert seen == [f"text {index}" for index in reversed(range(5))]
    refused = api.call("GET", f"/conversations/{DIRECT_ID}/messages")
    assert (refused.status_code, refused.json()["code"]) == (404, "conversation_not_found")
    refused = api.call("GET", f"/conversations/{CHANNEL_ID}/messages?before=missing")
    assert (refused.status_code, refused.json()["code"]) == (422, "invalid_page_cursor")


def test_read_state_is_shared_by_devices_and_never_moves_back(api: Api) -> None:
    store_channel(api.bench)
    for index in range(3):
        hear(api.bench, packet_id=9100 + index)
    phone = api.second_session()
    path = f"/conversations/{CHANNEL_ID}/read"
    rows = messages(api.bench)
    assert api.conversation(CHANNEL_ID)["unread"] == 3
    moved = phone.call("PUT", path, {"sequence": rows[1].sequence}).json()
    assert moved["sequence"] == rows[1].sequence
    assert api.conversation(CHANNEL_ID)["unread"] == 1
    behind = api.call("PUT", path, {"sequence": rows[0].sequence}).json()
    assert behind["sequence"] == rows[1].sequence
    # A position past the end must not hide a message that arrives later.
    assert api.call("PUT", path, {"sequence": 2**62}).json()["sequence"] == rows[2].sequence
    hear(api.bench, packet_id=9200)
    assert api.conversation(CHANNEL_ID)["unread"] == 1
    # A credential is another reader, with a position of its own.
    assert api.conversation(CHANNEL_ID, api.credential("messages:read"))["unread"] == 4
    assert api.bench.count(MessageReadRow) == 1


def test_parallel_devices_keep_the_furthest_read_position(api: Api) -> None:
    store_channel(api.bench)
    for index in range(20):
        hear(api.bench, packet_id=9100 + index)
    phone, path = api.second_session(), f"/conversations/{CHANNEL_ID}/read"
    rows = messages(api.bench)
    with ThreadPoolExecutor(2) as pool:
        for behind, ahead in pairwise(rows):
            values = [{"sequence": ahead.sequence}, {"sequence": behind.sequence}]
            sent = [
                pool.submit(device.call, "PUT", path, value)
                for device, value in zip((phone, api), values, strict=True)
            ]
            assert all(item.result(timeout=10).status_code == 200 for item in sent)
            with api.bench.session() as session:
                stored = session.scalars(select(MessageReadRow.sequence)).one()
            assert stored == ahead.sequence


def test_only_messages_that_can_be_read_count_as_unread(api: Api) -> None:
    store_channel(api.bench, enabled=False)
    hear(api.bench)
    assert api.conversation(CHANNEL_ID)["unread"] == 0
    store_channel(api.bench)
    hear(api.bench, packet_id=9002)
    hear(api.bench, packet_id=9003, ingest_class="device_cache")
    assert api.conversation(CHANNEL_ID)["unread"] == 1
    assert api.call("DELETE", f"/conversations/{CHANNEL_ID}/text").status_code == 204
    assert api.conversation(CHANNEL_ID)["unread"] == 0


def test_an_administrator_chooses_what_a_channel_stores(api: Api) -> None:
    hear(api.bench)
    path = f"/conversations/{CHANNEL_ID}/storage"
    assert api.conversation(CHANNEL_ID)["stores_text"] is True
    saved = api.call("PUT", path, {"revision": 0, "stores_text": False}, key=(key := str(uuid4())))
    assert (saved.json()["stores_text"], saved.json()["revision"]) == (False, 1)
    repeated = api.call("PUT", path, {"revision": 0, "stores_text": False}, key=key)
    assert repeated.json() == saved.json()
    stale = api.call("PUT", path, {"revision": 0, "stores_text": True})
    assert (stale.status_code, stale.json()["code"]) == (409, "revision_conflict")
    hear(api.bench, packet_id=9002)
    assert api.texts(CHANNEL_ID) == [None, SENTINEL]


def test_a_network_can_stop_storing_direct_messages(api: Api) -> None:
    own = RADIO_NODES[RADIO_A]
    hear(api.bench, direct_to=own)
    (policy,) = api.get("/conversations")["policies"]
    assert (policy["store_direct"], policy["revision"]) == (True, 0)
    saved = api.call("PUT", f"/message-policies/{NETWORK}", {"revision": 0, "store_direct": False})
    assert saved.json() == {**policy, "store_direct": False, "revision": 1}
    hear(api.bench, direct_to=own, packet_id=9002, body="not stored")
    assert api.texts(DIRECT_ID) == [None, SENTINEL]
    assert tables_with(api.bench, "not stored") == set()
    refused = api.call(
        "PUT", f"/conversations/{DIRECT_ID}/storage", {"revision": 0, "stores_text": True}
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "storage_follows_network")


@pytest.mark.parametrize("scope", ["message", "conversation", "everything"])
def test_deleted_text_does_not_return(api: Api, scope: str) -> None:
    store_channel(api.bench)
    at = api.bench.clock.now
    hear(api.bench, received_at=at)
    # This text waits for the projector when the deletion happens.
    hear(api.bench, packet_id=9002, body="still waiting", project=False)
    (message,) = messages(api.bench)
    path = {
        "message": f"/messages/{message.id}/text",
        "conversation": f"/conversations/{CHANNEL_ID}/text",
        "everything": "/message-text",
    }[scope]
    api.bench.clock.advance(1)
    assert api.call("DELETE", path).status_code == 204
    if scope != "message":
        assert inputs(api.bench) == [None]
    # A second source reports its delayed copy after the deletion.
    hear(api.bench, RADIO_B, received_at=at)
    states = [item.text_state for item in messages(api.bench)]
    assert states[0] == TextState.DELETED
    assert SENTINEL not in texts(api.bench)
    assert tables_with(api.bench, SENTINEL) == set()
    if scope != "message":
        assert tables_with(api.bench, "still waiting") == set()
    api.bench.clock.advance(5)
    hear(api.bench, packet_id=9003, body="a new message")
    assert texts(api.bench)[-1] == "a new message"


def test_a_deletion_is_audited_without_a_name_or_text(api: Api) -> None:
    store_channel(api.bench)
    hear(api.bench)
    assert api.call("DELETE", "/message-text").status_code == 204
    with api.bench.session() as session:
        rows = session.scalars(select(AuditRow).where(AuditRow.action == "messages.delete")).all()
    assert [(row.target_id, row.result) for row in rows] == [("all", "deleted")]


def test_known_channels_appear_before_their_first_message(api: Api) -> None:
    api.bench.report(RADIO_A, radio_channel_names={"0": "LongFast", "1": "Fictional"})
    MessageWorker(wall_clock=api.bench.clock).run_if_due(api.bench.projector)
    found = api.get("/conversations")["conversations"]
    assert {item["channel"] for item in found} >= {"LongFast", "Fictional"}
    assert all(
        item["latest_at"] is None and item["stores_text"] and item["revision"] == 0
        for item in found
    )


def test_a_direct_conversation_opens_before_its_first_message(api: Api) -> None:
    api.bench.introduce(SENDER)
    radios = {item["source_id"] for item in api.get("/conversations")["radios"]}
    assert RADIO_A in radios and BROKER not in radios
    value = {"source_id": RADIO_A, "node_id": SENDER_ID}
    opened = api.call("POST", "/conversations", value)
    assert opened.status_code == 200 and opened.json()["id"] == DIRECT_ID
    assert {item["native_id"]: item["own"] for item in opened.json()["nodes"]} == {
        node(SENDER): False,
        node(RADIO_NODES[RADIO_A]): True,
    }
    assert api.call("POST", "/conversations", value).json() == opened.json()
    for changes, code in (
        ({"source_id": BROKER}, "source_not_command_radio"),
        ({"source_id": "missing"}, "source_not_found"),
        ({"node_id": "missing"}, "node_not_found"),
    ):
        assert api.call("POST", "/conversations", {**value, **changes}).json()["code"] == code


def test_messages_cursor_stays_stable_on_non_message_observations(api: Api) -> None:
    before = api.get("/snapshot")
    assert before["messages_cursor"] == f"{api.bench.epoch}:0"
    api.bench.introduce(SENDER)
    api.bench.observe(
        RADIO_A,
        packet_id=9901,
        port="TELEMETRY_APP",
        text=None,
        packet_type="telemetry",
        payload="telemetry",
    )
    api.bench.project()
    after = api.get("/snapshot")
    assert after["cursor"] != before["cursor"]
    assert after["messages_cursor"] == before["messages_cursor"]


def test_reply_preview_resolves_parent_from_earlier_page_and_distinguishes_missing_parent(
    api: Api,
) -> None:
    api.bench.introduce(SENDER)
    store_channel(api.bench)
    hear(api.bench, packet_id=9100, body="Parent on older page")
    for idx in range(3):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9101 + idx, body=f"Filler {idx}")
    api.bench.clock.advance(10)
    hear(api.bench, packet_id=9110, body="Reply to older", reply_to=9100)
    api.bench.clock.advance(10)
    hear(api.bench, packet_id=9111, body="Reply to missing", reply_to=99999)

    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=2")
    missing_reply, older_reply = page["messages"]
    parent_row = messages(api.bench)[0]

    assert older_reply["answers_packet"] is True
    assert older_reply["reply_to"] == parent_row.id
    preview = older_reply["reply_preview"]
    assert preview is not None
    assert preview["id"] == parent_row.id
    assert preview["text"] == "Parent on older page"
    assert preview["text_state"] == "stored"
    assert preview["outgoing"] is False
    assert preview["sender"]["native_id"] == node(SENDER)

    assert missing_reply["answers_packet"] is True
    assert missing_reply["reply_to"] is None
    assert missing_reply["reply_preview"] is None


def test_reply_preview_resolves_under_clock_skew_and_packet_id_reuse(api: Api) -> None:
    store_channel(api.bench)
    t0 = api.bench.clock.now
    # Reply recorded 10 seconds earlier than its parent due to source clock skew.
    hear(api.bench, packet_id=9200, body="Parent with later clock", received_at=t0)
    hear(
        api.bench,
        packet_id=9201,
        body="Reply 10s earlier",
        reply_to=9200,
        received_at=t0 - timedelta(seconds=10),
    )
    # Reuse packet_id 9200 a day later, then reply to the reused parent.
    api.bench.clock.advance(86_500)
    t1 = api.bench.clock.now
    hear(api.bench, packet_id=9200, body="Reused parent", payload="reused", received_at=t1)
    hear(
        api.bench,
        packet_id=9202,
        body="Reply to reused",
        reply_to=9200,
        received_at=t1 + timedelta(seconds=5),
    )

    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10")
    by_text = {item["text"]: item for item in page["messages"]}
    assert by_text["Reply 10s earlier"]["reply_preview"]["text"] == "Parent with later clock"
    assert by_text["Reply to reused"]["reply_preview"]["text"] == "Reused parent"


def test_reactions_attach_to_parent_even_days_later_and_respect_packet_id_reuse(
    api: Api,
) -> None:
    store_channel(api.bench)
    t0 = api.bench.clock.now
    hear(api.bench, packet_id=9300, body="Original parent", received_at=t0)
    # Two days later, someone reacts to the original parent, then packet_id 9300 is reused.
    api.bench.clock.advance(2 * 86_400)
    t1 = api.bench.clock.now
    hear(api.bench, packet_id=9301, body="👍", reply_to=9300, tapback=True, received_at=t1)
    api.bench.clock.advance(86_400)
    t2 = api.bench.clock.now
    hear(api.bench, packet_id=9300, body="Reused parent", payload="reused", received_at=t2)
    hear(
        api.bench,
        packet_id=9302,
        body="🔥",
        reply_to=9300,
        tapback=True,
        received_at=t2 + timedelta(seconds=10),
    )

    # Default reactions=listed preserves legacy behavior (tapbacks in messages, reactions empty).
    listed = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10")
    assert len(listed["messages"]) == 4
    assert all(item["reactions"] == [] for item in listed["messages"])

    # reactions=attached excludes tapbacks from page count and attaches each to its exact parent.
    attached = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10&reactions=attached")
    assert len(attached["messages"]) == 2
    by_text = {item["text"]: item for item in attached["messages"]}
    assert [r["text"] for r in by_text["Original parent"]["reactions"]] == ["👍"]
    assert [r["text"] for r in by_text["Reused parent"]["reactions"]] == ["🔥"]


def test_a_message_shows_only_the_first_reactions_of_a_crowd(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(message_views, "MAX_REACTIONS_PER_MESSAGE", 2)
    for packet_id in (9300, 9310):
        hear(api.bench, packet_id=packet_id)
        for place, emoji in enumerate(("👍", "🔥", "🎉"), start=1):
            api.bench.clock.advance(1)
            hear(
                api.bench,
                packet_id=packet_id + place,
                body=emoji,
                reply_to=packet_id,
                tapback=True,
            )
    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10&reactions=attached")
    shown = [[item["text"] for item in message["reactions"]] for message in page["messages"]]
    assert shown == [["👍", "🔥"], ["👍", "🔥"]]


def test_reactions_to_an_older_message_do_not_use_up_those_of_a_new_one(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(message_views, "MAX_REACTIONS_PER_MESSAGE", 2)
    store_channel(api.bench)
    for body, reactions, first_id in (("Older", "👍🔥🎉", 9400), ("Newer", "👋🎈🌲", 9410)):
        # The radio uses the packet ID 9400 again a day later.
        api.bench.clock.advance(86_500)
        hear(api.bench, packet_id=9400, body=body, payload=body)
        for place, emoji in enumerate(reactions, start=1):
            api.bench.clock.advance(1)
            hear(api.bench, packet_id=first_id + place, body=emoji, reply_to=9400, tapback=True)
    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10&reactions=attached")
    shown = {
        message["text"]: [item["text"] for item in message["reactions"]]
        for message in page["messages"]
    }
    assert shown == {"Older": ["👍", "🔥"], "Newer": ["👋", "🎈"]}


def test_before_and_after_cursors_survive_expired_boundary_row(api: Api) -> None:
    store_channel(api.bench)
    for idx in range(9):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9500 + idx, body=f"msg {idx}")

    # Walk three pages older through the HTTP API.
    p1 = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=3&reactions=attached")
    assert [m["text"] for m in p1["messages"]] == ["msg 8", "msg 7", "msg 6"]
    assert p1["next_before"] is not None and p1["next_after"] is None

    # Delete the boundary row (msg 6) to simulate 90-day retention expiration.
    boundary_id = p1["messages"][-1]["id"]
    api.bench.edit(
        lambda session: (
            session.execute(delete(MessageRow).where(MessageRow.id == boundary_id)) and None
        )
    )

    p2 = api.get(
        f"/conversations/{CHANNEL_ID}/messages?limit=3&reactions=attached&before={p1['next_before']}"
    )
    assert [m["text"] for m in p2["messages"]] == ["msg 5", "msg 4", "msg 3"]
    assert p2["next_before"] is not None and p2["next_after"] is not None

    p3 = api.get(
        f"/conversations/{CHANNEL_ID}/messages?limit=3&reactions=attached&before={p2['next_before']}"
    )
    assert [m["text"] for m in p3["messages"]] == ["msg 2", "msg 1", "msg 0"]
    assert p3["next_before"] is None and p3["next_after"] is not None

    # Delete the boundary row of p3 (msg 2) and walk three pages newer via next_after.
    p3_top_id = p3["messages"][0]["id"]
    api.bench.edit(
        lambda session: (
            session.execute(delete(MessageRow).where(MessageRow.id == p3_top_id)) and None
        )
    )
    n1 = api.get(
        f"/conversations/{CHANNEL_ID}/messages?limit=2&reactions=attached&after={p3['next_after']}"
    )
    assert [m["text"] for m in n1["messages"]] == ["msg 4", "msg 3"]
    assert n1["next_after"] is not None
    n2 = api.get(
        f"/conversations/{CHANNEL_ID}/messages?limit=2&reactions=attached&after={n1['next_after']}"
    )
    assert [m["text"] for m in n2["messages"]] == ["msg 7", "msg 5"]
    assert n2["next_after"] is not None
    n3 = api.get(
        f"/conversations/{CHANNEL_ID}/messages?limit=2&reactions=attached&after={n2['next_after']}"
    )
    assert [m["text"] for m in n3["messages"]] == ["msg 8"]
    assert n3["next_after"] is None


def test_legacy_message_id_before_cursor_still_works(api: Api) -> None:
    store_channel(api.bench)
    for idx in range(4):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9520 + idx, body=f"legacy {idx}")
    rows = messages(api.bench)
    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=2&before={rows[2].id}")
    assert [m["text"] for m in page["messages"]] == ["legacy 1", "legacy 0"]
    # after requires an encoded cursor, not a legacy message ID.
    bad = api.call("GET", f"/conversations/{CHANNEL_ID}/messages?after={rows[1].id}")
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_page_cursor")


def test_pages_count_only_messages_and_not_reactions(api: Api) -> None:
    store_channel(api.bench)
    for idx in range(10):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9550 + idx, body=f"real {idx}")
        for r in range(2):
            api.bench.clock.advance(1)
            hear(
                api.bench,
                packet_id=9600 + idx * 10 + r,
                body="👍",
                reply_to=9550 + idx,
                tapback=True,
            )
    attached = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10&reactions=attached")
    assert len(attached["messages"]) == 10
    assert attached["next_before"] is None
    assert all(len(m["reactions"]) == 2 for m in attached["messages"])

    listed = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10&reactions=listed")
    assert len(listed["messages"]) == 10
    assert listed["next_before"] is not None
    assert all(m["reactions"] == [] for m in listed["messages"])


def test_around_pages_in_both_directions_without_gaps_or_duplicates(api: Api) -> None:
    store_channel(api.bench)
    for idx in range(15):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9700 + idx, body=f"item {idx}")
    api.bench.clock.advance(5)
    hear(api.bench, packet_id=9799, body="👍", reply_to=9707, tapback=True)
    rows = messages(api.bench)
    real_rows = [r for r in rows if not r.tapback]
    tap_row = next(r for r in rows if r.tapback)

    # A tapback can never be an around target in either reactions mode.
    for mode in ("listed", "attached"):
        missing = api.call(
            "GET", f"/conversations/{CHANNEL_ID}/messages?around={tap_row.id}&reactions={mode}"
        )
        assert (missing.status_code, missing.json()["code"]) == (404, "message_not_found")

    target = real_rows[7]
    center = api.get(
        f"/conversations/{CHANNEL_ID}/messages?around={target.id}&limit=3&reactions=attached"
    )
    assert center["anchor_id"] == target.id
    assert [m["text"] for m in center["messages"]] == ["item 8", "item 7", "item 6"]
    assert center["next_before"] is not None and center["next_after"] is not None

    # Walk older to the beginning (3+ pages).
    older_texts: list[str] = []
    cursor = center["next_before"]
    pages_older = 0
    while cursor is not None:
        page = api.get(
            f"/conversations/{CHANNEL_ID}/messages?before={cursor}&limit=2&reactions=attached"
        )
        older_texts.extend(m["text"] for m in page["messages"])
        cursor = page["next_before"]
        pages_older += 1
    assert pages_older == 3
    assert older_texts == ["item 5", "item 4", "item 3", "item 2", "item 1", "item 0"]

    # Walk newer to the live end (3+ pages).
    newer_pages: list[list[str]] = []
    cursor = center["next_after"]
    while cursor is not None:
        page = api.get(
            f"/conversations/{CHANNEL_ID}/messages?after={cursor}&limit=2&reactions=attached"
        )
        newer_pages.append([m["text"] for m in page["messages"]])
        cursor = page["next_after"]
    assert len(newer_pages) == 3
    newer_texts = [t for batch in reversed(newer_pages) for t in batch]
    assert newer_texts == ["item 14", "item 13", "item 12", "item 11", "item 10", "item 9"]

    combined = [*newer_texts, *[m["text"] for m in center["messages"]], *older_texts]
    assert combined == [f"item {i}" for i in reversed(range(15))]

    # Also works in listed mode.
    listed_center = api.get(
        f"/conversations/{CHANNEL_ID}/messages?around={target.id}&limit=3&reactions=listed"
    )
    assert listed_center["anchor_id"] == target.id
    assert target.id in [m["id"] for m in listed_center["messages"]]


def test_anchor_unread_opens_at_first_unread_even_past_50_unread_and_falls_back_when_all_read(
    api: Api,
) -> None:
    store_channel(api.bench)
    for idx in range(70):
        api.bench.clock.advance(5)
        hear(api.bench, packet_id=9800 + idx, body=f"u {idx}")
    rows = messages(api.bench)
    assert (
        api.call(
            "PUT", f"/conversations/{CHANNEL_ID}/read", {"sequence": rows[9].sequence}
        ).status_code
        == 200
    )

    page = api.get(
        f"/conversations/{CHANNEL_ID}/messages?anchor=unread&limit=20&reactions=attached"
    )
    assert page["anchor_id"] == rows[10].id
    assert page["first_unread_id"] == rows[10].id
    assert page["next_before"] is not None and page["next_after"] is not None
    # 5 read messages before m10 (m5..m9), m10 itself, and 14 newer unread (m11..m24).
    assert [m["text"] for m in page["messages"]] == [f"u {i}" for i in reversed(range(5, 25))]

    # Mark all read: anchor=unread falls back to latest.
    assert (
        api.call(
            "PUT", f"/conversations/{CHANNEL_ID}/read", {"sequence": rows[-1].sequence}
        ).status_code
        == 200
    )
    fallback = api.get(
        f"/conversations/{CHANNEL_ID}/messages?anchor=unread&limit=20&reactions=attached"
    )
    assert fallback["anchor_id"] is None
    assert fallback["first_unread_id"] is None
    assert fallback["next_after"] is None
    assert fallback["messages"][0]["text"] == "u 69"


def test_mutually_exclusive_paging_parameters_return_422(api: Api) -> None:
    store_channel(api.bench)
    hear(api.bench, packet_id=9901, body="solo")
    (row,) = messages(api.bench)
    for query in (
        f"before={row.id}&after={row.id}",
        f"before={row.id}&around={row.id}",
        f"after={row.id}&around={row.id}",
        f"before={row.id}&anchor=latest",
        f"around={row.id}&anchor=unread",
    ):
        res = api.call("GET", f"/conversations/{CHANNEL_ID}/messages?{query}")
        assert (res.status_code, res.json()["code"]) == (422, "invalid_page_cursor"), query


@pytest.mark.parametrize("at", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_a_cursor_outside_the_calendar_is_refused(api: Api, at: str) -> None:
    store_channel(api.bench)
    hear(api.bench, packet_id=9901, body="solo")
    (row,) = messages(api.bench)
    token = base64.urlsafe_b64encode(json.dumps([1, at, row.id]).encode()).decode().rstrip("=")
    for path in (
        f"/conversations?before={token}",
        f"/conversations/{CHANNEL_ID}/messages?before={token}",
        f"/conversations/{CHANNEL_ID}/messages?after={token}",
    ):
        res = api.call("GET", path)
        assert (res.status_code, res.json()["code"]) == (422, "invalid_page_cursor"), path


def test_empty_conversations_sort_after_active_and_list_paginates_without_gaps(api: Api) -> None:
    keys = [ConversationKey.for_channel(NETWORK, name) for name in ("Alpha", "Beta", "Gamma")]
    for idx, key in enumerate(keys):
        store_channel(api.bench, key=key)
        api.bench.clock.advance(60)
        hear(api.bench, packet_id=9910 + idx, channel=key.channel, body=f"msg {idx}")
    # Empty channels created after all active messages must still sort last.
    api.bench.clock.advance(60)
    empty_keys = [ConversationKey.for_channel(NETWORK, name) for name in ("QuietA", "QuietB")]
    for key in empty_keys:
        store_channel(api.bench, key=key, enabled=False)

    seen_names: list[str] = []
    pages = 0
    cursor: str | None = None
    while True:
        suffix = f"&before={cursor}" if cursor is not None else ""
        listed = api.get(f"/conversations?limit=2{suffix}")
        assert listed["max_sequence"] > 0
        seen_names.extend(item["channel"] for item in listed["conversations"])
        pages += 1
        cursor = listed["next_before"]
        if cursor is None:
            assert listed["truncated"] is False
            break
        assert listed["truncated"] is True
    assert pages == 3
    # Active conversations first (newest to oldest), then empty conversations.
    assert seen_names[:3] == ["Gamma", "Beta", "Alpha"]
    assert set(seen_names[3:]) == {"QuietA", "QuietB"}


def test_catch_up_flags_report_peer_wrote_last_and_replies_to_you_accurately(
    api: Api,
) -> None:
    own = RADIO_NODES[RADIO_A]
    # Direct conversation: own message, then peer replies to own, plus a tapback on own.
    hear(api.bench, BROKER, sender=own, direct_to=SENDER, packet_id=9930, body="Own hello")
    api.bench.clock.advance(10)
    hear(
        api.bench,
        sender=SENDER,
        direct_to=own,
        packet_id=9931,
        body="Peer reply to own",
        reply_to=9930,
    )
    api.bench.clock.advance(10)
    hear(
        api.bench,
        sender=SENDER,
        direct_to=own,
        packet_id=9932,
        body="👍",
        reply_to=9930,
        tapback=True,
    )
    direct = api.conversation(DIRECT_ID)
    direct_rows = [r for r in messages(api.bench, direct_key()) if not r.tapback]
    assert direct["peer_wrote_last"] is True
    assert direct["replies_to_you"]["count"] == 1
    assert direct["latest_sequence"] == direct_rows[-1].sequence

    # Own reply clears peer_wrote_last while unread peer message remains.
    api.bench.clock.advance(10)
    hear(api.bench, BROKER, sender=own, direct_to=SENDER, packet_id=9933, body="Own follow-up")
    assert api.conversation(DIRECT_ID)["peer_wrote_last"] is False

    # Reading alone leaves the reply for review.
    path, last = f"/conversations/{DIRECT_ID}/read", direct_rows[-1].sequence
    read = api.call("PUT", path, {"sequence": last}).json()
    reply = direct_rows[1]
    expected = {
        "count": 1,
        "next_id": reply.id,
        "next_sequence": reply.sequence,
        "reviewed_sequence": 0,
    }
    assert read == {"conversation_id": DIRECT_ID, "sequence": last, "replies_to_you": expected}
    direct = api.conversation(DIRECT_ID)
    assert (direct["unread"], direct["replies_to_you"]) == (0, expected)
    reviewed = api.call("PUT", path, {"sequence": 0, "reviewed_sequence": last}).json()
    assert reviewed["sequence"] == last
    assert reviewed["replies_to_you"] == {
        "count": 0,
        "next_id": None,
        "next_sequence": None,
        "reviewed_sequence": last,
    }

    # Channel conversation: peer replies to own (counts) and peer replies to peer (does not count).
    store_channel(api.bench)
    hear(api.bench, BROKER, sender=own, packet_id=9940, body="Own channel post")
    api.bench.clock.advance(10)
    hear(api.bench, sender=SENDER, packet_id=9941, body="Reply to own", reply_to=9940)
    api.bench.clock.advance(10)
    hear(api.bench, sender=SENDER + 1, packet_id=9942, body="Reply to peer", reply_to=9941)
    ch = api.conversation(CHANNEL_ID)
    assert ch["peer_wrote_last"] is False
    assert ch["replies_to_you"]["count"] == 1


def test_reading_without_a_waiting_reply_reports_the_review_position(api: Api) -> None:
    store_channel(api.bench)
    hear(api.bench, body="Nobody is addressed here")
    last = messages(api.bench)[0].sequence
    path = f"/conversations/{CHANNEL_ID}/read"
    for sequence in (last, 0):
        read = api.call("PUT", path, {"sequence": sequence}).json()
        assert read["replies_to_you"]["reviewed_sequence"] == last
    assert api.conversation(CHANNEL_ID)["replies_to_you"]["reviewed_sequence"] == last


def test_replies_to_you_are_reviewed_from_the_oldest_by_each_account(api: Api) -> None:
    own, other = RADIO_NODES[RADIO_A], api.credential("messages:read")
    store_channel(api.bench)
    path = f"/conversations/{CHANNEL_ID}/read"

    def waiting(headers: dict[str, str] | None = None) -> tuple[int, str | None]:
        found = api.conversation(CHANNEL_ID, headers)["replies_to_you"]
        return found["count"], found["next_id"]

    hear(api.bench, BROKER, sender=own, packet_id=9950, body="Who can hear this?")
    for index in range(3):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9951 + index, body=f"Answer {index}", reply_to=9950)
    # A message that took a long way has an old time. Its place in the order is the newest one.
    hear(
        api.bench,
        packet_id=9954,
        body="Late answer",
        reply_to=9950,
        received_at=api.bench.clock.now - timedelta(seconds=25),
    )
    answers = sorted(messages(api.bench), key=lambda row: row.sequence)[1:]
    assert [row.packet_id for row in answers] == [9951, 9952, 9953, 9954]
    assert waiting() == waiting(other) == (4, answers[0].id)

    for left, answer in ((3, answers[1]), (2, answers[2])):
        place = api.conversation(CHANNEL_ID)["replies_to_you"]["next_sequence"]
        api.call("PUT", path, {"sequence": 0, "reviewed_sequence": place})
        assert waiting() == (left, answer.id)
    # A device that is behind takes nothing back, and the other account has its own position.
    api.call("PUT", path, {"sequence": 0, "reviewed_sequence": answers[0].sequence})
    assert waiting() == (2, answers[2].id)
    assert waiting(other) == (4, answers[0].id)

    # Nobody can read a deleted answer, so it does not wait either.
    assert api.call("DELETE", f"/messages/{answers[2].id}/text").status_code == 204
    assert waiting() == (1, answers[3].id)

    # Everything can be read while a reply still waits.
    api.call("PUT", path, {"sequence": answers[3].sequence})
    assert api.conversation(CHANNEL_ID)["unread"] == 0 and waiting() == (1, answers[3].id)
    assert api.call("PUT", "/conversations/read", {}).json()["updated"] == 1
    assert waiting() == (0, None)


def test_a_mention_of_an_own_radio_counts_as_a_reply_to_you(api: Api) -> None:
    own = RADIO_NODES[RADIO_A]
    store_channel(api.bench)
    api.bench.introduce(own)
    hear(api.bench, BROKER, sender=own, packet_id=9960, body="First")
    name = f"Node {own:x}"
    bodies = {
        f"@{node(own)} can you hear me?": True,
        f"Hello {name.upper()}, good morning": True,
        f"{name}: yes": True,
        f"{name}s are many": False,
        f"x{node(own)}0": False,
        f"Hello {node(SENDER)}": False,
    }
    for index, (body, counts) in enumerate(bodies.items()):
        before = api.conversation(CHANNEL_ID)["replies_to_you"]["count"]
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9961 + index, body=body)
        after = api.conversation(CHANNEL_ID)["replies_to_you"]["count"]
        assert after - before == counts, body
        newest = api.get(f"/conversations/{CHANNEL_ID}/messages")["messages"][0]
        assert (newest["text"], newest["to_you"]) == (body, counts)


def test_the_search_for_replies_reads_only_the_newest_messages(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = RADIO_NODES[RADIO_A]
    store_channel(api.bench)
    api.bench.introduce(own)
    hear(api.bench, packet_id=9970, body=f"@{node(own)} first")
    for index in range(3):
        api.bench.clock.advance(10)
        hear(api.bench, packet_id=9971 + index, body="Fictional report")

    def counted() -> int:
        return int(api.conversation(CHANNEL_ID)["replies_to_you"]["count"])

    monkeypatch.setattr(message_views, "REPLY_SCAN", 4)
    assert counted() == 1
    monkeypatch.setattr(message_views, "REPLY_SCAN", 3)
    assert counted() == 0


def test_a_zero_signal_counts_only_beside_a_signal_strength(api: Api) -> None:
    store_channel(api.bench)
    for index, strength in enumerate((-90.0, None)):
        api.bench.clock.advance(10)
        hear(
            api.bench,
            packet_id=9980 + index,
            snr_db=0.0,
            rssi_dbm=strength,
            notes=("snr_presence_implicit",),
        )
    missing, measured = api.get(f"/conversations/{CHANNEL_ID}/messages")["messages"]
    assert [item["snr_db"] for item in measured["receptions"]] == [0]
    assert [item["snr_db"] for item in missing["receptions"]] == [None]


def test_a_sender_has_the_newest_of_its_short_names(api: Api) -> None:
    store_channel(api.bench)
    hear(api.bench, body="Hello")
    for short_name in ("ZED", "ABLE"):
        api.bench.clock.advance(10)
        api.bench.observe(
            sender=SENDER,
            text=None,
            port=4,
            packet_type="nodeinfo",
            node_claim=NodeClaim(SENDER, "Fictional node", short_name),
        )
        api.bench.project()
        sender = api.get(f"/conversations/{CHANNEL_ID}/messages")["messages"][0]["sender"]
        assert (sender["name"], sender["short_name"]) == ("Fictional node", short_name)


def test_replies_count_without_stored_text_and_between_other_people_they_do_not(api: Api) -> None:
    own = RADIO_NODES[RADIO_A]
    store_channel(api.bench, enabled=False)
    hear(api.bench, BROKER, sender=own, packet_id=9970, body="Mine")
    hear(api.bench, packet_id=9971, body="Theirs")
    hear(api.bench, packet_id=9972, body="To me", reply_to=9970)
    # More answers between other people than the limit do not hide the one to this person.
    for index in range(MAX_UNREAD + 1):
        hear(api.bench, packet_id=10_000 + index, body="To them", reply_to=9971, project=False)
    api.bench.project()
    hear(api.bench, packet_id=9973, body="To me again", reply_to=9970)
    assert api.conversation(CHANNEL_ID)["unread"] == 0
    first = next(row for row in messages(api.bench) if row.packet_id == 9972)
    found = api.conversation(CHANNEL_ID)["replies_to_you"]
    assert (found["count"], found["next_id"]) == (2, first.id)
    newest, other = api.get(f"/conversations/{CHANNEL_ID}/messages")["messages"][:2]
    assert (newest["packet_id"], newest["to_you"], other["to_you"]) == (9973, True, False)


def test_unread_total_counts_beyond_page_limit_and_excludes_tapbacks(api: Api) -> None:
    counts = [("Ch1", 2), ("Ch2", 3), ("Ch3", 4)]
    pkt = 9950
    for name, count in counts:
        key = ConversationKey.for_channel(NETWORK, name)
        store_channel(api.bench, key=key)
        for _ in range(count):
            api.bench.clock.advance(5)
            hear(api.bench, packet_id=pkt, channel=name, body=f"msg {pkt}")
            pkt += 1
        # Add a tapback that must not count toward unread_total.
        api.bench.clock.advance(1)
        hear(api.bench, packet_id=pkt, channel=name, body="👍", reply_to=pkt - 1, tapback=True)
        pkt += 1

    listed = api.get("/conversations?limit=1")
    assert len(listed["conversations"]) == 1
    assert listed["truncated"] is True
    assert listed["unread_total"] == 9
    assert listed["max_sequence"] >= 9


def test_mark_all_read_advances_monotonically_respects_up_to_sequence_and_announces(
    api: Api,
) -> None:
    ch1 = ConversationKey.for_channel(NETWORK, "First")
    ch2 = ConversationKey.for_channel(NETWORK, "Second")
    store_channel(api.bench, key=ch1)
    store_channel(api.bench, key=ch2)
    hear(api.bench, packet_id=9970, channel="First", body="One")
    hear(api.bench, packet_id=9971, channel="Second", body="Two")

    listed = api.get("/conversations")
    max_seq = listed["max_sequence"]
    assert listed["unread_total"] == 2

    # A new message arrives after the list was read.
    api.bench.clock.advance(5)
    hear(api.bench, packet_id=9972, channel="First", body="Three after load")
    api.bench.project()
    cursor_before = api.get("/snapshot")["messages_cursor"]

    res = api.call("PUT", "/conversations/read", {"up_to_sequence": max_seq})
    assert res.status_code == 200, res.text
    assert res.json() == {"updated": 2, "read_sequence": max_seq}
    api.bench.project()
    assert api.get("/snapshot")["messages_cursor"] != cursor_before
    # The message that arrived after max_seq remains unread.
    assert api.get("/conversations")["unread_total"] == 1

    # Repeating with an older sequence does nothing and never moves backward.
    older = api.call("PUT", "/conversations/read", {"up_to_sequence": max_seq - 1})
    assert older.status_code == 200 and older.json() == {"updated": 0, "read_sequence": 0}

    # Unknown network_id returns 404.
    unknown = api.call("PUT", "/conversations/read", {"network_id": "missing-net"})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "network_not_found")

    # Mark remaining unread without up_to_sequence.
    final = api.call("PUT", "/conversations/read", {})
    assert final.status_code == 200 and final.json()["updated"] == 1
    assert api.get("/conversations")["unread_total"] == 0


def test_search_matches_terms_filters_paginates_and_reports_unsearchable_coverage(
    api: Api,
) -> None:
    api.bench.introduce(SENDER)
    api.bench.introduce(SENDER + 1)
    store_channel(api.bench)
    unsearchable = ConversationKey.for_channel(NETWORK, "Beacon Test")
    store_channel(api.bench, key=unsearchable, enabled=False)
    hear(api.bench, packet_id=9810, channel="Beacon Test", body="bridge hidden")

    t0 = api.bench.clock.now
    hear(api.bench, sender=SENDER, packet_id=9811, body="Maple Creek bridge plank one")
    api.bench.clock.advance(60)
    hear(
        api.bench,
        sender=SENDER + 1,
        packet_id=9812,
        body="Checked maple creek bridge bolts",
        reply_to=9811,
    )
    api.bench.clock.advance(60)
    hear(
        api.bench,
        sender=SENDER,
        direct_to=RADIO_NODES[RADIO_A],
        packet_id=9813,
        body="Direct bridge update for harbor",
    )
    api.bench.clock.advance(60)
    t_end = api.bench.clock.now

    # Multi-term case-insensitive AND search with pagination.
    p1 = api.call("POST", "/messages/search", {"query": "MAPLE bridge", "limit": 1})
    assert p1.status_code == 200, p1.text
    d1 = p1.json()
    assert d1["retention_days"] == 30
    assert len(d1["hits"]) == 1
    assert d1["hits"][0]["message"]["packet_id"] == 9812
    assert d1["hits"][0]["message"]["reply_preview"]["text"] == "Maple Creek bridge plank one"
    assert d1["hits"][0]["message"]["reactions"] == []
    assert d1["hits"][0]["conversation_channel"] == "Fictional"
    assert d1["next_before"] is not None
    assert [c["channel"] for c in d1["unsearchable_channels"]] == ["Beacon Test"]
    assert d1["unsearchable_channels_truncated"] is False
    assert d1["missing_text_count"] == 1

    p2 = api.call(
        "POST",
        "/messages/search",
        {"query": "MAPLE bridge", "limit": 1, "before": d1["next_before"]},
    )
    assert p2.status_code == 200, p2.text
    d2 = p2.json()
    assert [h["message"]["packet_id"] for h in d2["hits"]] == [9811]
    assert d2["next_before"] is None

    # Filter by conversation_id, sender_id, and date range.
    direct_only = api.call(
        "POST",
        "/messages/search",
        {"query": "bridge", "conversation_id": DIRECT_ID},
    )
    assert direct_only.status_code == 200
    assert [h["message"]["packet_id"] for h in direct_only.json()["hits"]] == [9813]
    assert direct_only.json()["hits"][0]["conversation_kind"] == "direct"
    assert len(direct_only.json()["hits"][0]["conversation_nodes"]) == 2
    assert direct_only.json()["unsearchable_channels"] == []

    by_sender = api.call("POST", "/messages/search", {"query": "bridge", "sender_id": SENDER_ID})
    assert by_sender.status_code == 200
    assert [h["message"]["packet_id"] for h in by_sender.json()["hits"]] == [9813, 9811]

    by_date = api.call(
        "POST",
        "/messages/search",
        {
            "query": "",
            "since": (t0 + timedelta(seconds=30)).isoformat(),
            "until": t_end.isoformat(),
        },
    )
    assert by_date.status_code == 200
    assert [h["message"]["packet_id"] for h in by_date.json()["hits"]] == [9813, 9812]

    # Validation and error codes.
    unknown = api.call("POST", "/messages/search", {"query": "bridge", "conversation_id": "nope"})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "conversation_not_found")
    for bad_body, code in (
        ({"query": "   "}, "invalid_search_query"),
        ({"query": "x" * 121}, "invalid_search_query"),
        ({"query": "a b c d e f g h i"}, "invalid_search_query"),
        ({"query": "bad\x07query"}, "invalid_search_query"),
        (
            {"since": t_end.isoformat(), "until": t0.isoformat()},
            "invalid_search_range",
        ),
        ({"since": "0001-01-01T00:00:00+14:00"}, "invalid_search_range"),
        ({"until": "9999-12-31T23:59:59-12:00"}, "invalid_search_range"),
    ):
        res = api.call("POST", "/messages/search", bad_body)
        assert (res.status_code, res.json()["code"]) == (422, code), bad_body


def test_search_treats_percent_underscore_and_backslash_as_literal_characters(api: Api) -> None:
    store_channel(api.bench)
    samples = [
        (9820, "Battery at 50% now"),
        (9821, "Battery at 500 now"),
        (9822, "file_name_1"),
        (9823, "fileXnameX1"),
        (9824, r"path\to\log"),
        (9825, "pathtolog"),
    ]
    for pkt, body in samples:
        api.bench.clock.advance(5)
        hear(api.bench, packet_id=pkt, body=body)

    for term, expected_pkt in (("50%", 9820), ("file_name", 9822), (r"path\to", 9824)):
        res = api.call("POST", "/messages/search", {"query": term})
        assert res.status_code == 200, res.text
        assert [h["message"]["packet_id"] for h in res.json()["hits"]] == [expected_pkt], term


def test_search_excludes_deleted_expired_unsaved_and_tapback_immediately(api: Api) -> None:
    store_channel(api.bench)
    hear(api.bench, packet_id=9830, body="Old lantern note")
    api.bench.clock.advance(31 * 86_400)
    # Even before maintenance sweeps message_text, 31-day-old text must not match.
    hear(api.bench, packet_id=9831, body="Fresh lantern note")
    hear(api.bench, packet_id=9832, body="lantern", reply_to=9831, tapback=True)

    before_del = api.call("POST", "/messages/search", {"query": "lantern"})
    assert before_del.status_code == 200
    assert [h["message"]["packet_id"] for h in before_del.json()["hits"]] == [9831]

    fresh_id = next(m.id for m in messages(api.bench) if m.packet_id == 9831)
    assert api.call("DELETE", f"/messages/{fresh_id}/text").status_code == 204

    after_del = api.call("POST", "/messages/search", {"query": "lantern"})
    assert after_del.status_code == 200
    assert after_del.json()["hits"] == []
    assert after_del.json()["missing_text_count"] == 2
