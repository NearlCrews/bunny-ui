"""A message leaves once, or not at all, and shows only what is known about its delivery."""

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    ChannelMessage,
    ClientPacket,
    CommandError,
    CommandRequest,
    CommandTarget,
    Operation,
)
from bunnyui.domain.commands import Command, CommandEvidence, EvidenceKind
from bunnyui.domain.messages import MessageOrigin, TextState
from bunnyui.domain.observations import Protocol
from bunnyui.ports.virtual_nodes import ReplayPacket
from bunnyui.services.messages import EXPIRY, RESPONSE_SECONDS
from bunnyui.storage import commands
from bunnyui.storage.command_tables import CommandTextRow
from bunnyui.storage.message_replay import deleted_packets
from bunnyui.storage.models import UIEvent
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui_meshtastic.command_wire import encode_command
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from sqlalchemy.exc import OperationalError

from backend.tests.messages.support import (
    CHANNEL_ID,
    DIRECT_ID,
    SENTINEL,
    Api,
    direct_key,
    hear,
    messages,
    node,
    store_channel,
    tables_with,
)
from backend.tests.messages.support import api as api
from backend.tests.rules.bench import (
    BROKER,
    CHANNELS,
    NETWORK,
    RADIO_A,
    RADIO_NODES,
    SENDER,
    SENDER_ID,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule

pytestmark = pytest.mark.integration
OWN = RADIO_NODES[RADIO_A]
KEY = b"k" * 32


def send(
    api: Api,
    conversation: str = CHANNEL_ID,
    text: str = SENTINEL,
    *,
    key: str | None = None,
    **changes: Any,
) -> Any:
    value = {"source_id": RADIO_A, "text": text, "epoch": api.bench.epoch, **changes}
    return api.call("POST", f"/conversations/{conversation}/messages", value, key=key)


def open_channel(api: Api, *, stored: bool = True) -> None:
    store_channel(api.bench, enabled=stored)


def open_direct(api: Api, public_key: bytes | None = KEY) -> None:
    api.bench.set_identity(SENDER_ID, public_key=public_key)
    value = {"source_id": RADIO_A, "node_id": SENDER_ID}
    assert api.call("POST", "/conversations", value).status_code == 200


def evidence(bench: RuleBench, command: Command, kind: EvidenceKind, origin: int) -> None:
    """Record a confirmation or an error that the given node sent."""
    assert command.dispatch is not None
    bench.commands.add_evidence(
        command.request.id,
        CommandEvidence(
            kind,
            RADIO_A,
            1,
            NETWORK,
            command.dispatch.packet_id,
            node(origin),
            node(OWN),
            bench.clock.now,
            "live",
            error_code="no_channel" if kind is EvidenceKind.ROUTING_ERROR else None,
        ),
        bench.epoch,
    )


def latest(api: Api, conversation: str = CHANNEL_ID) -> dict[str, Any]:
    return api.get(f"/conversations/{conversation}/messages")["messages"][0]


def claimed(bench: RuleBench) -> Command:
    command = bench.claim()
    assert command is not None and command.dispatch is not None
    return command


def test_a_message_is_in_its_conversation_from_the_start(api: Api) -> None:
    open_channel(api)
    response = send(api)
    assert response.status_code == 202, response.text
    sent = response.json()
    assert (sent["text"], sent["origin"], sent["outgoing"]) == (SENTINEL, "web", True)
    assert sent["sender"]["native_id"] == node(OWN)
    assert (sent["delivery"]["state"], sent["receptions"]) == ("waiting", [])
    assert api.conversation(CHANNEL_ID)["unread"] == 0
    command = claimed(api.bench)
    packet = mesh_pb2.ToRadio.FromString(encode_command(command)).packet
    assert packet.decoded.payload.decode() == SENTINEL and packet.to == 0xFFFFFFFF
    # A broadcast has no node that could confirm it, so the radio must not ask for that.
    assert not packet.want_ack and not packet.pki_encrypted
    assert latest(api)["delivery"]["state"] == "dispatched"


def test_a_copy_of_a_sent_message_joins_it(api: Api) -> None:
    open_channel(api)
    send(api)
    command = claimed(api.bench)
    assert command.dispatch is not None
    api.bench.clock.advance(2)
    hear(api.bench, BROKER, body=None, sender=OWN, packet_id=command.dispatch.packet_id)
    (message,) = messages(api.bench)
    assert (message.packet_id, message.origin) == (command.dispatch.packet_id, MessageOrigin.WEB)
    assert [item["source_id"] for item in message.receptions] == [BROKER]
    assert latest(api)["text"] == SENTINEL


def test_text_that_is_not_stored_disappears_when_the_message_leaves(api: Api) -> None:
    open_channel(api, stored=False)
    sent = send(api).json()
    assert (sent["text"], sent["text_state"]) == (None, "not_stored")
    assert tables_with(api.bench, SENTINEL) == {"radio_command_text"}
    assert claimed(api.bench).request.message.text == SENTINEL  # type: ignore[union-attr]
    assert tables_with(api.bench, SENTINEL) == set()


def test_a_direct_message_is_delivered_only_when_its_target_confirms(api: Api) -> None:
    open_direct(api)
    assert send(api, DIRECT_ID).status_code == 202
    command = claimed(api.bench)
    packet = mesh_pb2.ToRadio.FromString(encode_command(command)).packet
    assert (packet.to, packet.want_ack) == (SENDER, True)
    assert packet.pki_encrypted and packet.public_key == KEY
    # The radio reports that it repeated its own packet. The target said nothing.
    evidence(api.bench, command, EvidenceKind.ROUTING_ACK, OWN)
    assert latest(api, DIRECT_ID)["delivery"]["state"] == "dispatched"
    evidence(api.bench, command, EvidenceKind.ROUTING_ACK, SENDER)
    assert latest(api, DIRECT_ID)["delivery"]["state"] == "delivered"


@pytest.mark.parametrize("direct", [True, False])
def test_silence_is_no_confirmation_and_never_a_failure(api: Api, direct: bool) -> None:
    open_channel(api)
    open_direct(api)
    conversation = DIRECT_ID if direct else CHANNEL_ID
    send(api, conversation)
    api.bench.end_period(claimed(api.bench))
    state = latest(api, conversation)["delivery"]["state"]
    assert state == ("no_confirmation" if direct else "dispatched")
    assert api.bench.claim() is None


def test_a_refusal_by_the_radio_names_its_reason(api: Api) -> None:
    open_direct(api)
    send(api, DIRECT_ID)
    evidence(api.bench, claimed(api.bench), EvidenceKind.ROUTING_ERROR, OWN)
    delivery = latest(api, DIRECT_ID)["delivery"]
    assert (delivery["state"], delivery["reason"]) == ("refused", "no_channel")


def test_an_interrupted_write_stays_unknown_and_is_not_repeated(api: Api) -> None:
    open_channel(api)
    send(api)
    command = claimed(api.bench)
    api.bench.commands.fail_dispatch(command.request.id, api.bench.radio(), api.bench.epoch)
    assert latest(api)["delivery"]["state"] == "unknown"
    api.bench.clock.advance(60)
    api.bench.report()
    assert api.bench.claim() is None


def test_a_retry_of_a_request_sends_nothing_again(api: Api) -> None:
    open_channel(api)
    key = str(uuid4())
    first = send(api, key=key).json()
    claimed(api.bench)
    again = send(api, key=key).json()
    assert again["id"] == first["id"] and again["delivery"]["state"] == "dispatched"
    assert len(api.bench.queued()) == len(messages(api.bench)) == 1
    open_direct(api)
    conflict = send(api, DIRECT_ID, key=key)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "idempotency_conflict")


def test_a_reused_request_key_with_another_message_is_refused(api: Api) -> None:
    open_channel(api)
    hear(api.bench)
    answered = messages(api.bench)[0].id
    key = str(uuid4())
    first = send(api, key=key, reply_to=answered)
    assert first.status_code == 202
    others: list[dict[str, Any]] = [
        {"text": "Another text", "reply_to": answered},
        {"reply_to": None},
        {"reply_to": answered, "tapback": True, "text": "👍"},
    ]
    hear(api.bench, direct_to=OWN)
    foreign = latest(api, DIRECT_ID)
    others.extend({"reply_to": item} for item in [foreign["id"], first.json()["id"], "missing"])
    for changes in others:
        conflict = send(api, key=key, **changes)
        assert (conflict.status_code, conflict.json()["code"]) == (409, "idempotency_conflict")
    assert send(api, key=key, reply_to=answered).json()["id"] == first.json()["id"]
    assert len(api.bench.queued()) == 1


@pytest.mark.parametrize("other_sender", [False, True])
def test_a_reply_leaves_once_when_two_messages_have_one_packet_id(
    api: Api, other_sender: bool
) -> None:
    open_channel(api)
    hear(api.bench, body="The first message")
    api.bench.clock.advance(5 if other_sender else 86_500)
    api.bench.report()
    changes: dict[str, Any] = {"sender": SENDER + 1} if other_sender else {}
    hear(api.bench, body="Another message", payload="another", **changes)
    answered = [row.id for row in messages(api.bench)]
    assert len(answered) == 2
    for reply_to in answered:
        key = str(uuid4())
        before = len(api.bench.queued())
        first = send(api, key=key, reply_to=reply_to)
        assert first.status_code == 202, first.text
        assert send(api, key=key, reply_to=reply_to).json()["id"] == first.json()["id"]
        assert len(api.bench.queued()) == before + 1


def test_a_failure_before_the_commit_of_a_claim_sends_the_message_once(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_channel(api, stored=False)
    send(api)

    def broken(*_values: Any) -> None:
        raise OperationalError("fictional", None, Exception("connection lost"))

    with monkeypatch.context() as failing:
        failing.setattr(commands, "name_sent_packet", broken)
        with pytest.raises(OperationalError):
            api.bench.claim()
    # Nothing left, and the only copy of the text still waits.
    assert latest(api)["delivery"]["state"] == "waiting"
    assert tables_with(api.bench, SENTINEL) == {"radio_command_text"}
    command = claimed(api.bench)
    assert command.request.message is not None and command.request.message.text == SENTINEL
    assert api.bench.claim() is None and tables_with(api.bench, SENTINEL) == set()


def test_a_claim_whose_result_was_lost_stays_unknown(api: Api) -> None:
    """The process or its database connection ends between the commit and the write."""
    open_channel(api)
    send(api)
    command = claimed(api.bench)
    api.bench.clock.advance(1)
    api.bench.report()
    # The source starts again. It knows no packet of the earlier session.
    api.bench.commands.settle_lost(
        api.bench.radio(), api.bench.epoch, cutoff=api.bench.clock.now, active=frozenset()
    )
    shown = latest(api)
    assert (shown["delivery"]["state"], shown["text"]) == ("unknown", SENTINEL)
    assert command.dispatch is not None
    assert [row.packet_id for row in messages(api.bench)] == [command.dispatch.packet_id]
    api.bench.clock.advance(60)
    api.bench.report()
    assert api.bench.claim() is None


def test_a_message_that_waits_too_long_does_not_leave(api: Api) -> None:
    open_channel(api, stored=False)
    send(api)
    api.bench.clock.advance(EXPIRY.total_seconds() + 1)
    api.bench.report()
    assert api.bench.claim() is None
    assert latest(api)["delivery"]["state"] == "expired"
    assert tables_with(api.bench, SENTINEL) == set()


def test_a_restored_database_sends_no_earlier_message(api: Api) -> None:
    open_channel(api)
    epoch = api.bench.epoch
    send(api)
    api.bench.restore(paused=False)
    assert api.bench.claim() is None
    refused = send(api, epoch=epoch)
    assert (refused.status_code, refused.json()["code"]) == (409, "command_restore_epoch")


def test_an_answer_names_the_packet_that_it_answers(api: Api) -> None:
    open_channel(api)
    hear(api.bench)
    (received,) = messages(api.bench)
    waiting = send(api, text="👍", reply_to=received.id, tapback=True).json()
    assert (waiting["reply_to"], waiting["tapback"]) == (received.id, True)
    early = send(api, reply_to=waiting["id"])
    assert (early.status_code, early.json()["code"]) == (409, "message_not_sent_yet")
    data = mesh_pb2.ToRadio.FromString(encode_command(claimed(api.bench))).packet.decoded
    assert (data.reply_id, data.emoji) == (9001, 1)
    missing = send(api, text="x", tapback=True)
    assert (missing.status_code, missing.json()["code"]) == (404, "message_not_found")


def test_unusable_text_is_refused_before_it_is_queued(api: Api) -> None:
    open_channel(api)
    # Bytes count, not characters.
    for text in (" ", "é" * 101, "a\0b", "a\x1bb"):
        response = send(api, text=text)
        assert (response.status_code, response.json()["code"]) == (422, "invalid_message_text")
    assert send(api, text="é" * 100).status_code == 202


def test_each_radio_explains_why_it_cannot_send(api: Api) -> None:
    def reasons(conversation: str) -> dict[str, tuple[str | None, int | None]]:
        found = api.get(f"/conversations/{conversation}/senders")
        assert (found["max_bytes"], found["paused"]) == (200, False)
        return {
            item["source_id"]: (item["reason"], item["channel_index"]) for item in found["senders"]
        }

    open_channel(api)
    open_direct(api, public_key=None)
    api.bench.report("radio-b", radio_channel_names={"0": "Second", "1": "Fictional"})
    assert reasons(CHANNEL_ID) == {RADIO_A: (None, 0), "radio-b": (None, 1)}
    # Only the radio of the conversation can answer as itself.
    assert reasons(DIRECT_ID) == {RADIO_A: ("direct_key_unknown", 0)}
    assert send(api, DIRECT_ID).json()["code"] == "direct_key_unknown"
    assert send(api, DIRECT_ID, source_id="radio-b").json()["code"] == "radio_not_in_conversation"

    api.bench.set_identity(SENDER_ID, public_key=KEY, identity_state="conflicted")
    assert send(api, DIRECT_ID).json()["code"] == "identity_conflict"

    api.bench.report("radio-b", radio_channel_names={"0": "Second"})
    api.bench.report(RADIO_A, state="reconnecting")
    assert reasons(CHANNEL_ID) == {
        RADIO_A: ("no_verified_radio_session", 0),
        "radio-b": ("radio_channel_missing", None),
    }
    assert send(api).json()["code"] == "no_verified_radio_session"
    assert send(api, source_id="radio-b").json()["code"] == "radio_channel_missing"
    assert send(api, source_id=BROKER).json()["code"] == "source_not_command_radio"
    assert api.bench.queued() == [] and messages(api.bench) == []


def test_each_radio_says_whether_a_channel_also_goes_out_over_mqtt(api: Api) -> None:
    open_channel(api)
    open_direct(api)
    api.bench.report("radio-b", radio_channel_names={"0": "Second", "1": "Fictional"})
    api.bench.report(RADIO_A, mqtt_uplink_channels=[0])

    def over_mqtt(conversation: str) -> dict[str, bool]:
        found = api.get(f"/conversations/{conversation}/senders")
        return {item["source_id"]: item["over_mqtt"] for item in found["senders"]}

    assert over_mqtt(CHANNEL_ID) == {RADIO_A: True, "radio-b": False}
    # Only its receiver can read a direct message, whichever way it goes.
    assert over_mqtt(DIRECT_ID) == {RADIO_A: False}


def test_a_change_of_delivery_tells_open_screens(api: Api) -> None:
    open_channel(api)
    send(api)
    api.bench.project()
    changed = UIEvent.kind == "messages.changed"
    before = api.bench.count(UIEvent, changed)
    claimed(api.bench)
    api.bench.project()
    assert api.bench.count(UIEvent, changed) == before + 1


def app_request(bench: RuleBench, packet_id: int = 5001) -> CommandRequest:
    now = bench.clock.now
    return CommandRequest(
        id=uuid4().hex,
        operation=Operation.CHANNEL_TEXT,
        radio=bench.radio(),
        target=CommandTarget(NETWORK, Protocol.MESHTASTIC, BROADCAST_ID, False, broadcast=True),
        created_at=now,
        expires_at=now + EXPIRY,
        response_timeout_seconds=RESPONSE_SECONDS,
        message=ChannelMessage(None, SENTINEL),
        client=ClientPacket("endpoint", packet_id),
    )


@pytest.mark.parametrize("stored", [True, False])
def test_a_message_of_an_app_follows_the_rule_of_its_channel(api: Api, stored: bool) -> None:
    bench = api.bench
    open_channel(api, stored=stored)

    def add(session: Any) -> None:
        session.add(
            VirtualNodeRow(
                id="endpoint", revision=1, name="Fictional", source_id=RADIO_A, port=4403,
                enabled=True, lan=False, tailnet=False, max_sessions=8, can_send=True,
                created_at=bench.clock.now, updated_at=bench.clock.now,
            )
        )  # fmt: skip

    bench.edit(add)
    request = app_request(bench)
    bench.commands.submit(request, "virtual-node:endpoint", request.id, bench.epoch)
    assert bench.count(CommandTextRow) == 0
    command = bench.commands.claim_next(
        bench.radio(),
        bench.epoch,
        channels=CHANNELS,
        mqtt_channels=frozenset(),
        held=frozenset({request.id}),
    )
    assert command is not None and command.request.message is not None
    # The process that holds the original writes it. The queue never returns it.
    assert command.request.message.text is None
    hear(bench, BROKER, body=None, sender=OWN, packet_id=5001)
    (message,) = messages(bench)
    assert (message.origin, message.packet_id) == (MessageOrigin.APP, 5001)
    assert message.text_state == (TextState.STORED if stored else TextState.NOT_STORED)
    assert tables_with(bench, SENTINEL) == ({"message_text"} if stored else set())
    assert len(message.receptions) == 1


def test_the_answer_of_a_rule_appears_in_the_conversation(api: Api) -> None:
    open_channel(api)
    api.bench.enable(message_rule())
    hear(api.bench, body="ping")
    api.bench.settle()
    answer = latest(api)
    assert (answer["origin"], answer["outgoing"]) == ("rule", True)
    assert answer["text"] and answer["reply_to"] == messages(api.bench)[0].id


def test_cancel_requires_radio_control_or_the_original_sender(api: Api) -> None:
    open_channel(api, stored=False)
    sender = api.credential("messages:send", "messages:read")
    value = {"source_id": RADIO_A, "text": SENTINEL, "epoch": api.bench.epoch}
    sent = api.call("POST", f"/conversations/{CHANNEL_ID}/messages", value, headers=sender)
    path = f"/commands/{sent.json()['delivery']['command_id']}/cancel"
    key = str(uuid4())
    for scopes in [("messages:read",), ("messages:send",), ("messages:read", "messages:send")]:
        refused = api.call("POST", path, headers=api.credential(*scopes), key=key)
        assert (refused.status_code, refused.json()["code"]) == (403, "permission_denied")
    assert tables_with(api.bench, SENTINEL) == {"radio_command_text"}
    for _ in range(2):
        assert api.call("POST", path, headers=sender, key=key).status_code == 200
    assert latest(api)["delivery"]["state"] == "canceled"
    assert api.bench.claim() is None
    assert tables_with(api.bench, SENTINEL) == set()


def test_deleting_history_does_not_cancel_a_waiting_send(api: Api) -> None:
    open_channel(api)
    message = send(api).json()
    assert api.call("DELETE", f"/messages/{message['id']}/text").is_success
    assert latest(api)["text_state"] == "deleted"
    assert tables_with(api.bench, SENTINEL) == {"radio_command_text"}
    body = claimed(api.bench).request.message
    assert body is not None and body.text == SENTINEL
    assert tables_with(api.bench, SENTINEL) == set()


@pytest.mark.parametrize("repin", [False, True])
def test_a_changed_recipient_blocks_submission_and_dispatch(api: Api, repin: bool) -> None:
    open_direct(api)
    assert api.call(
        "PUT", f"/message-policies/{NETWORK}", {"revision": 0, "store_direct": False}
    ).is_success
    sent = send(api, DIRECT_ID)
    assert sent.status_code == 202, sent.text
    original = api.bench.commands.get(api.bench.queued()[0].id).request
    if repin:
        api.bench.set_identity(SENDER_ID, public_key=b"x" * 32)
    else:
        api.bench.set_identity(SENDER_ID, identity_state="conflicted")
    with pytest.raises(CommandError, match="identity_conflict"):
        api.bench.commands.submit(
            original.with_text(SENTINEL), "sender", str(uuid4()), api.bench.epoch
        )
    assert api.bench.claim() is None
    delivery = latest(api, DIRECT_ID)["delivery"]
    assert (delivery["state"], delivery["reason"]) == ("refused", "identity_conflict")
    assert tables_with(api.bench, SENTINEL) == set()


def test_requests_across_command_and_message_routes_conflict(api: Api) -> None:
    open_channel(api)
    open_direct(api)
    value = {
        "source_id": RADIO_A,
        "node_id": SENDER_ID,
        "operation": "traceroute",
        "epoch": api.bench.epoch,
    }
    for message_first in (True, False):
        key = str(uuid4())

        def diagnostic(key: str = key) -> Any:
            return api.call("POST", "/commands", value, key=key)

        first = send(api, key=key) if message_first else diagnostic()
        assert first.status_code == 202, first.text
        conflict = diagnostic() if message_first else send(api, key=key)
        assert (conflict.status_code, conflict.json()["code"]) == (409, "idempotency_conflict")


def test_tapbacks_are_short_and_single_line(api: Api) -> None:
    open_channel(api)
    hear(api.bench)
    reply = latest(api)["id"]
    for text in ("👍" * 5, "👍\n👍"):
        response = send(api, text=text, reply_to=reply, tapback=True)
        assert (response.status_code, response.json()["code"]) == (422, "invalid_tapback")
    assert send(api, text="👍" * 4, reply_to=reply, tapback=True).status_code == 202
    with pytest.raises(CommandError, match="invalid_message_text"):
        ChannelMessage(None, "bad\0text")


def test_replay_uses_the_channel_at_reception_after_a_slot_change(api: Api) -> None:
    open_channel(api)
    cached = ReplayPacket(RADIO_A, SENDER, 0xFFFFFFFF, "Fictional", 100, api.bench.clock.now)
    other = ReplayPacket(RADIO_A, SENDER, 0xFFFFFFFF, "Second", 101, api.bench.clock.now)
    api.bench.report(RADIO_A, radio_channel_names={"0": "Second"})
    assert api.call("DELETE", f"/conversations/{CHANNEL_ID}/text").is_success
    with api.bench.session() as session:
        assert deleted_packets(session, (cached, other)) == ({cached}, set())


def test_a_number_that_a_node_uses_again_does_not_hide_its_new_message(api: Api) -> None:
    bench = api.bench
    open_channel(api)
    cached = ReplayPacket(RADIO_A, SENDER, 0xFFFFFFFF, "Fictional", 100, bench.clock.now)
    hear(bench, packet_id=100, payload="first")
    assert api.call("DELETE", f"/messages/{latest(api)['id']}/text").is_success
    bench.clock.advance(3600)
    again = replace(cached, at=bench.clock.now)
    with bench.session() as session:
        # Until the projector records the new message, only the deleted one is known.
        assert deleted_packets(session, (cached, again)) == ({cached}, {again})
    hear(bench, packet_id=100, payload="second", body="A new text")
    late = replace(cached, at=cached.at + timedelta(minutes=1))
    unnamed = replace(again, channel_name=None)
    with bench.session() as session:
        assert deleted_packets(session, (cached, late, again, unnamed)) == ({cached, late}, set())


def test_messages_cursor_advances_on_message_read_delivery_evidence_and_restore(api: Api) -> None:
    def cursor() -> str:
        api.bench.project()
        value = api.get("/snapshot")["messages_cursor"]
        assert isinstance(value, str)
        return value

    open_direct(api)
    c0 = cursor()
    hear(api.bench, direct_to=OWN, body="Incoming")
    c1 = cursor()
    assert c1 != c0

    seq = messages(api.bench, direct_key())[0].sequence
    assert api.call("PUT", f"/conversations/{DIRECT_ID}/read", {"sequence": seq}).status_code == 200
    c2 = cursor()
    assert c2 != c1

    assert send(api, DIRECT_ID, text="Outgoing").status_code == 202
    c3 = cursor()
    assert c3 != c2

    command = claimed(api.bench)
    c4 = cursor()
    assert c4 != c3

    # Inconclusive max_retransmit evidence keeps state dispatched, yet must advance messages_cursor.
    assert command.dispatch is not None
    api.bench.commands.add_evidence(
        command.request.id,
        CommandEvidence(
            EvidenceKind.ROUTING_ERROR,
            RADIO_A,
            1,
            NETWORK,
            command.dispatch.packet_id,
            node(OWN),
            node(OWN),
            api.bench.clock.now,
            "live",
            error_code="max_retransmit",
        ),
        api.bench.epoch,
    )
    c5 = cursor()
    assert c5 != c4

    # Pacing forecast change on a waiting message must also advance messages_cursor
    # even when CommandRow.state stays queued.
    assert send(api, DIRECT_ID, text="Waiting behind").status_code == 202
    assert api.bench.claim() is None
    api.bench.commands.add_evidence(
        command.request.id,
        CommandEvidence(
            EvidenceKind.ROUTING_ERROR,
            RADIO_A,
            1,
            NETWORK,
            command.dispatch.packet_id,
            node(OWN),
            node(OWN),
            api.bench.clock.now,
            "live",
            error_code="duty_cycle_limit",
        ),
        api.bench.epoch,
    )
    c6 = cursor()
    assert c6 != c5
    api.bench.clock.advance(1)
    assert api.bench.claim() is None
    c7 = cursor()
    assert c7 != c6

    old_epoch = api.bench.epoch
    api.bench.restore(paused=False)
    c8 = cursor()
    assert c8.split(":")[0] == api.bench.epoch
    assert api.bench.epoch != old_epoch


def test_dispatched_and_broker_accepted_are_never_shown_as_sent(api: Api) -> None:
    open_direct(api)
    assert send(api, DIRECT_ID).status_code == 202
    command = claimed(api.bench)
    assert command.dispatch is not None
    shown = latest(api, DIRECT_ID)
    assert shown["packet_id"] == command.dispatch.packet_id
    assert shown["delivery"]["state"] == "dispatched"
    assert shown["delivery"]["earliest_send_at"] is None
    assert shown["delivery"]["dispatched_at"] is not None
    assert shown["delivery"]["response_deadline"] is not None
    # Broker ack, self copy, MQTT copy, and self routing ack never prove RF transmission.
    for kind, gateway, via_mqtt, origin in (
        (EvidenceKind.BROKER_ACK, None, False, OWN),
        (EvidenceKind.BROKER_COPY, node(OWN), False, OWN),
        (EvidenceKind.BROKER_COPY, node(SENDER), True, OWN),
        (EvidenceKind.ROUTING_ACK, None, False, OWN),
    ):
        api.bench.commands.add_evidence(
            command.request.id,
            CommandEvidence(
                kind,
                RADIO_A,
                1,
                NETWORK,
                command.dispatch.packet_id,
                node(origin),
                node(SENDER if kind is EvidenceKind.BROKER_COPY else OWN),
                api.bench.clock.now,
                "live",
                gateway_id=gateway,
                via_mqtt=via_mqtt,
            ),
            api.bench.epoch,
        )
        assert latest(api, DIRECT_ID)["delivery"]["state"] == "dispatched"


def test_sent_requires_transmit_report_gateway_handled_or_other_rf_reception(api: Api) -> None:
    open_channel(api)
    api.bench.introduce(SENDER)

    # 1. TRANSMIT_REPORT promotes to sent and names the reporting source.
    assert send(api, text="Report proof").status_code == 202
    cmd1 = claimed(api.bench)
    assert cmd1.dispatch is not None
    assert latest(api)["delivery"]["state"] == "dispatched"
    api.bench.commands.add_evidence(
        cmd1.request.id,
        CommandEvidence(
            EvidenceKind.TRANSMIT_REPORT,
            RADIO_A,
            1,
            NETWORK,
            cmd1.dispatch.packet_id,
            node(OWN),
            "!ffffffff",
            api.bench.clock.now,
            "live",
        ),
        api.bench.epoch,
    )
    d1 = latest(api)["delivery"]
    assert d1["state"] == "sent"
    assert d1["evidence"][0]["kind"] == "transmit_report"
    assert d1["evidence"][0]["source_name"] == f"Fictional {RADIO_A}"

    # 2. Remote RF BROKER_COPY promotes to sent and names the uplinking gateway.
    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="Gateway proof").status_code == 202
    cmd2 = claimed(api.bench)
    assert cmd2.dispatch is not None
    api.bench.commands.add_evidence(
        cmd2.request.id,
        CommandEvidence(
            EvidenceKind.BROKER_COPY,
            RADIO_A,
            1,
            NETWORK,
            cmd2.dispatch.packet_id,
            node(OWN),
            "!ffffffff",
            api.bench.clock.now,
            "live",
            gateway_id=node(SENDER),
            via_mqtt=False,
        ),
        api.bench.epoch,
    )
    d2 = latest(api)["delivery"]
    assert d2["state"] == "sent"
    assert d2["evidence"][0]["gateway_id"] == node(SENDER)
    assert d2["evidence"][0]["gateway_name"] is not None

    # 3. MQTT reception does not prove RF transmission; another RF source does.
    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="RF proof").status_code == 202
    cmd3 = claimed(api.bench)
    assert cmd3.dispatch is not None
    hear(api.bench, BROKER, body=None, sender=OWN, packet_id=cmd3.dispatch.packet_id)
    assert latest(api)["delivery"]["state"] == "dispatched"
    hear(api.bench, "radio-b", body=None, sender=OWN, packet_id=cmd3.dispatch.packet_id)
    assert latest(api)["delivery"]["state"] == "sent"

    # 4. Own radio echo (0 hops) proves nothing; own radio hearing >= 1 hop proves repeat.
    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="Self hop proof").status_code == 202
    cmd4 = claimed(api.bench)
    assert cmd4.dispatch is not None
    hear(
        api.bench,
        RADIO_A,
        body=None,
        sender=OWN,
        packet_id=cmd4.dispatch.packet_id,
        hop_start=3,
        hop_limit=3,
    )
    assert latest(api)["delivery"]["state"] == "dispatched"
    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="Self repeated").status_code == 202
    cmd5 = claimed(api.bench)
    assert cmd5.dispatch is not None
    hear(
        api.bench,
        RADIO_A,
        body=None,
        sender=OWN,
        packet_id=cmd5.dispatch.packet_id,
        hop_start=3,
        hop_limit=2,
    )
    assert latest(api)["delivery"]["state"] == "sent"

    # 5. Conflicting payload reception never counts as transmission proof.
    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="Conflict check").status_code == 202
    cmd6 = claimed(api.bench)
    assert cmd6.dispatch is not None
    hear(
        api.bench,
        BROKER,
        body="First",
        payload="p1",
        sender=OWN,
        packet_id=cmd6.dispatch.packet_id,
    )
    hear(
        api.bench,
        "radio-b",
        body="Different",
        payload="p2",
        sender=OWN,
        packet_id=cmd6.dispatch.packet_id,
    )
    shown6 = latest(api)
    assert shown6["conflicting"] is True
    assert shown6["delivery"]["state"] == "dispatched"


def test_channel_no_response_without_proof_stays_dispatched_and_with_proof_is_sent(
    api: Api,
) -> None:
    open_channel(api)
    assert send(api, text="No proof").status_code == 202
    api.bench.end_period(claimed(api.bench))
    assert latest(api)["delivery"]["state"] == "dispatched"

    api.bench.clock.advance(60)
    api.bench.report()
    assert send(api, text="With proof").status_code == 202
    cmd = claimed(api.bench)
    assert cmd.dispatch is not None
    hear(api.bench, "radio-b", body=None, sender=OWN, packet_id=cmd.dispatch.packet_id)
    api.bench.end_period(cmd)
    assert latest(api)["delivery"]["state"] == "sent"


def test_delivery_exposes_timing_and_inconclusive_evidence_such_as_max_retransmit(
    api: Api,
) -> None:
    open_direct(api)
    assert send(api, DIRECT_ID, text="First").status_code == 202
    first_cmd = claimed(api.bench)
    assert first_cmd.dispatch is not None
    assert send(api, DIRECT_ID, text="Second").status_code == 202
    # Claim returns None due to radio pacing and records earliest_send_at on the waiting row.
    assert api.bench.claim() is None
    waiting_delivery = latest(api, DIRECT_ID)["delivery"]
    assert waiting_delivery["state"] == "waiting"
    assert waiting_delivery["queued_at"] is not None
    assert waiting_delivery["earliest_send_at"] is not None
    assert waiting_delivery["dispatched_at"] is None
    assert waiting_delivery["response_deadline"] is None

    # After dispatch, earliest_send_at becomes null even though the row retains its old value.
    api.bench.clock.advance(60)
    api.bench.report()
    second_cmd = claimed(api.bench)
    assert second_cmd.dispatch is not None
    dispatched_delivery = latest(api, DIRECT_ID)["delivery"]
    assert dispatched_delivery["state"] == "dispatched"
    assert dispatched_delivery["earliest_send_at"] is None
    assert dispatched_delivery["dispatched_at"] is not None
    assert dispatched_delivery["response_deadline"] is not None

    # Inconclusive max_retransmit stays in evidence without refusing the message.
    api.bench.commands.add_evidence(
        second_cmd.request.id,
        CommandEvidence(
            EvidenceKind.ROUTING_ERROR,
            RADIO_A,
            1,
            NETWORK,
            second_cmd.dispatch.packet_id,
            node(OWN),
            node(OWN),
            api.bench.clock.now,
            "live",
            error_code="max_retransmit",
        ),
        api.bench.epoch,
    )
    with_ev = latest(api, DIRECT_ID)["delivery"]
    assert with_ev["state"] == "dispatched" and with_ev["reason"] is None
    assert len(with_ev["evidence"]) == 1
    ev = with_ev["evidence"][0]
    assert (ev["kind"], ev["error_code"], ev["self_origin"], ev["source_id"]) == (
        "routing_error",
        "max_retransmit",
        True,
        RADIO_A,
    )


def test_can_cancel_matches_cancel_endpoint_for_owner_other_sender_rule_and_app(api: Api) -> None:
    open_channel(api)
    sender_a = api.credential("messages:send", "messages:read")
    sender_b = api.credential("messages:send", "messages:read")
    reader_only = api.credential("messages:read")
    value = {"source_id": RADIO_A, "text": "From A", "epoch": api.bench.epoch}
    sent_a = api.call("POST", f"/conversations/{CHANNEL_ID}/messages", value, headers=sender_a)
    assert sent_a.status_code == 202
    assert sent_a.json()["delivery"]["can_cancel"] is True

    # Rule message waiting in queue.
    api.bench.enable(message_rule())
    hear(api.bench, body="ping")
    api.bench.settle()

    # App message waiting in queue.
    def add_vn(session: Any) -> None:
        session.add(
            VirtualNodeRow(
                id="endpoint", revision=1, name="Fictional", source_id=RADIO_A, port=4403,
                enabled=True, lan=False, tailnet=False, max_sessions=8, can_send=True,
                created_at=api.bench.clock.now, updated_at=api.bench.clock.now,
            )
        )  # fmt: skip

    api.bench.edit(add_vn)
    req = app_request(api.bench)
    api.bench.commands.submit(req, "virtual-node:endpoint", req.id, api.bench.epoch)

    def by_origin(headers: dict[str, str] | None) -> dict[str, dict[str, Any]]:
        items = api.get(f"/conversations/{CHANNEL_ID}/messages", headers=headers)["messages"]
        return {item["origin"]: item["delivery"] for item in items if item["delivery"] is not None}

    owner_map = by_origin(None)
    a_map = by_origin(sender_a)
    b_map = by_origin(sender_b)
    r_map = by_origin(reader_only)

    assert all(owner_map[origin]["can_cancel"] is True for origin in ("web", "rule", "app"))
    assert a_map["web"]["can_cancel"] is True
    assert a_map["rule"]["can_cancel"] is False
    assert a_map["app"]["can_cancel"] is False
    assert all(b_map[origin]["can_cancel"] is False for origin in ("web", "rule", "app"))
    assert all(r_map[origin]["can_cancel"] is False for origin in ("web", "rule", "app"))

    # Verify HTTP cancel endpoint agrees with can_cancel.
    for origin in ("rule", "app"):
        cmd_id = a_map[origin]["command_id"]
        assert api.call("POST", f"/commands/{cmd_id}/cancel", headers=sender_a).status_code == 403
    web_cmd = a_map["web"]["command_id"]
    assert api.call("POST", f"/commands/{web_cmd}/cancel", headers=sender_b).status_code == 403
    assert api.call("POST", f"/commands/{web_cmd}/cancel", headers=sender_a).status_code == 200


def test_send_normalizes_crlf_and_cr_while_still_rejecting_tabs_and_nulls(api: Api) -> None:
    open_channel(api)
    key = str(uuid4())
    first = send(api, text="line one\r\nline two\rline three", key=key)
    assert first.status_code == 202, first.text
    assert first.json()["text"] == "line one\nline two\nline three"
    retry = send(api, text="line one\nline two\nline three", key=key)
    assert retry.status_code == 202 and retry.json()["id"] == first.json()["id"]

    hear(api.bench)
    reply_id = messages(api.bench)[-1].id
    for bad_tap in ("👍\r\n👍", "👍\r👍"):
        res = send(api, text=bad_tap, reply_to=reply_id, tapback=True)
        assert (res.status_code, res.json()["code"]) == (422, "invalid_tapback")
    for bad_text in ("a\tb", "a\0b"):
        res = send(api, text=bad_text)
        assert (res.status_code, res.json()["code"]) == (422, "invalid_message_text")
