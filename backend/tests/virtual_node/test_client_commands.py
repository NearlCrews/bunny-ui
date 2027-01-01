"""An app shares the durable queue, and its text never enters the database."""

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
    TelemetryKind,
)
from bunnyui.domain.commands import CommandState, EvidenceKind, record_evidence
from bunnyui.domain.observations import Protocol
from bunnyui.storage.command_codec import decode_request, encode_request
from bunnyui.storage.command_submission import MAX_WAITING_CLIENT
from bunnyui.storage.command_tables import CommandTextRow
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui_meshtastic.client_messages import sent_message
from bunnyui_meshtastic.command_wire import encode_command
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2, telemetry_pb2
from sqlalchemy import func, select, text

from backend.tests.commands.test_command_domain import (
    NOW,
    TARGET_ID,
    evidence,
    pacing,
    queued,
    request,
    send,
    target,
)
from backend.tests.commands.test_command_repository import (
    BROKER,
    NETWORK,
    SECOND_TARGET,
    SOURCE,
    TARGET_NODE,
    Bench,
    bench,
)

SECRET = "Fictional private words"
__all__ = ["bench"]
ENDPOINT, OTHER_ENDPOINT = "virtual-node-one", "virtual-node-two"


def client(packet_id: int = 4001, **changes: Any) -> ClientPacket:
    return replace(ClientPacket(ENDPOINT, packet_id, want_ack=True), **changes)


def channel_text(**changes: Any) -> CommandRequest:
    values: dict[str, Any] = {
        "operation": Operation.CHANNEL_TEXT,
        "target": target(native_id=BROADCAST_ID, broadcast=True),
        "message": ChannelMessage(None, SECRET),
        "client": client(),
    }
    return request(**{**values, **changes})


def direct_text(**changes: Any) -> CommandRequest:
    values: dict[str, Any] = {
        "operation": Operation.DIRECT_TEXT,
        "message": ChannelMessage(None, SECRET),
        "client": client(),
    }
    return request(**{**values, **changes})


# Domain rules


def test_a_message_names_what_its_packet_needs() -> None:
    assert channel_text().client == client() and channel_text(client=None).client is None
    for invalid, code in (
        (lambda: channel_text(client=None, message=ChannelMessage(None, "x" * 201)),
         "invalid_message_text"),
        # The browser sends a direct message only with the key of its target.
        (lambda: direct_text(client=None), "direct_key_unknown"),
        (lambda: direct_text(message=None), "invalid_message_target"),
        (lambda: direct_text(target=target(native_id=BROADCAST_ID, broadcast=True)),
         "invalid_message_target"),
        (lambda: ChannelMessage(None, "👍", tapback=True), "invalid_packet_id"),
        (lambda: ChannelMessage(None, "x" * 234), "invalid_message_text"),
        (lambda: client(0), "invalid_packet_id"),
        (lambda: client(target_key="short"), "invalid_public_key"),
        (lambda: request(
            operation=Operation.CHANNEL_REPLY,
            target=target(native_id=BROADCAST_ID, broadcast=True),
            message=ChannelMessage(None, "x"),
        ), "invalid_packet_id"),
    ):  # fmt: skip
        with pytest.raises(CommandError, match=code):
            invalid()
    assert SECRET not in repr(channel_text())


def test_a_stored_request_keeps_the_apps_choices_without_its_text() -> None:
    original = direct_text(
        message=ChannelMessage(91, SECRET, tapback=True),
        client=client(pki_encrypted=True, target_key="ab" * 32),
        telemetry=TelemetryKind.DEVICE,
    )
    stored = encode_request(original)
    assert SECRET not in repr(stored)
    assert decode_request(stored) == original.with_text(None)
    # A row from before this revision has none of the new fields.
    for name in ("client", "telemetry"):
        del stored[name]
    del stored["message"]["tapback"]
    stored["operation"] = Operation.CHANNEL_REPLY.value
    stored["target"] = {**stored["target"], "native_id": BROADCAST_ID, "broadcast": True}
    earlier = decode_request(stored)
    assert earlier.client is None and earlier.telemetry is TelemetryKind.DEVICE


def test_a_direct_message_completes_only_on_the_targets_acknowledgment() -> None:
    command, _ = send(queued(direct_text().with_text(None)), packet_id=4001)
    own = command.request.radio.physical_id
    ack = replace(evidence(kind=EvidenceKind.ROUTING_ACK), request_packet_id=4001)
    repeated = replace(ack, origin_id=own, destination_id=own, authenticity="unverified")
    assert record_evidence(command, repeated).command.state is CommandState.DISPATCHED
    assert record_evidence(command, ack).command.state is CommandState.COMPLETED


# Wire format


def test_the_packet_keeps_what_the_app_asked_for() -> None:
    command, _ = send(
        queued(
            direct_text(
                message=ChannelMessage(91, SECRET),
                client=client(pki_encrypted=True, target_key="ab" * 32),
            )
        ),
        packet_id=4001,
    )
    packet = mesh_pb2.ToRadio.FromString(encode_command(command)).packet
    assert (packet.id, packet.want_ack, packet.pki_encrypted) == (4001, True, True)
    assert (f"!{packet.to:08x}", packet.public_key) == (TARGET_ID, bytes.fromhex("ab" * 32))
    assert packet.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
    assert packet.decoded.payload.decode() == SECRET
    assert (packet.decoded.reply_id, packet.decoded.emoji) == (91, 0)
    assert not packet.decoded.want_response


def test_apps_never_see_the_recipients_key_as_the_key_of_their_own_radio() -> None:
    command, _ = send(
        queued(direct_text(client=client(pki_encrypted=True, target_key="ab" * 32))),
        packet_id=4001,
    )
    shown = mesh_pb2.FromRadio.FromString(sent_message(encode_command(command), 0x1234, NOW))
    assert getattr(shown.packet, "from") == 0x1234
    assert (shown.packet.pki_encrypted, shown.packet.public_key) == (True, b"")


def test_the_longest_message_still_fits_one_frame() -> None:
    command, _ = send(
        queued(
            channel_text(
                message=ChannelMessage(0xFFFFFFFF, "x" * 233, tapback=True),
                client=client(0xFFFFFFFF, pki_encrypted=True, target_key="ab" * 32),
            )
        ),
        pacing=pacing(target_id=BROADCAST_ID),
        packet_id=0xFFFFFFFF,
    )
    assert len(encode_command(command)) <= 512


def test_a_telemetry_request_names_the_wanted_measurement() -> None:
    for kind in TelemetryKind:
        command, _ = send(
            queued(request(operation=Operation.REQUEST_TELEMETRY, telemetry=kind)),
        )
        packet = mesh_pb2.ToRadio.FromString(encode_command(command)).packet
        wanted = telemetry_pb2.Telemetry.FromString(packet.decoded.payload)
        assert wanted.WhichOneof("variant") == kind.value


# The durable queue


def app_request(
    bench: Bench,
    packet_id: int,
    operation: Operation = Operation.DIRECT_TEXT,
    *,
    node: str = TARGET_NODE,
    endpoint: str = ENDPOINT,
) -> CommandRequest:
    broadcast = operation is Operation.CHANNEL_TEXT
    text_operation = operation in {Operation.CHANNEL_TEXT, Operation.DIRECT_TEXT}
    return CommandRequest(
        id="command-" + uuid4().hex,
        operation=operation,
        radio=bench.radio(),
        target=CommandTarget(
            NETWORK,
            Protocol.MESHTASTIC,
            BROADCAST_ID if broadcast else node,
            mqtt_only=False,
            broadcast=broadcast,
        ),
        created_at=bench.clock.now,
        expires_at=bench.clock.now + timedelta(seconds=60),
        message=ChannelMessage(None, SECRET) if text_operation else None,
        client=ClientPacket(endpoint, packet_id),
    )


@pytest.fixture
def endpoints(bench: Bench) -> None:
    """Add the two endpoints that the requests below name."""
    with bench.database.session() as session:
        for number, name in enumerate((ENDPOINT, OTHER_ENDPOINT)):
            session.add(
                VirtualNodeRow(
                    id=name, revision=1, name=name, source_id=SOURCE, port=4403 + number,
                    enabled=True, lan=False, tailnet=False, max_sessions=8, can_send=True,
                    created_at=bench.clock.now, updated_at=bench.clock.now,
                )
            )  # fmt: skip


def claim(bench: Bench, *held: CommandRequest) -> Any:
    return bench.repository.claim_next(
        bench.radio(),
        bench.epoch,
        channels=frozenset({0}),
        mqtt_channels=frozenset(),
        held=frozenset(item.id for item in held),
    )


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
def test_the_queue_never_holds_the_text_of_an_app(bench: Bench) -> None:
    waiting = app_request(bench, 5001)
    bench.submit(waiting)
    claimed = claim(bench, waiting)
    assert claimed.dispatch.packet_id == 5001 and claimed.request.message.text is None
    with bench.database.session() as session:
        assert session.scalar(select(func.count()).select_from(CommandTextRow)) == 0
        tables = session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        ).all()
        for table in tables:
            rows = session.execute(
                text(f'SELECT count(*) FROM "{table}" AS stored WHERE stored::text LIKE :words'),
                {"words": f"%{SECRET}%"},
            ).scalar_one()
            # The conversation keeps it, because its network stores direct messages.
            assert rows == (table == "message_text"), table


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
@pytest.mark.parametrize("operation", [Operation.CHANNEL_TEXT, Operation.TRACEROUTE])
def test_a_request_that_nobody_holds_is_rejected_and_not_sent(
    bench: Bench, operation: Operation
) -> None:
    lost, kept = app_request(bench, 5001, operation), app_request(bench, 5002)
    bench.submit(lost)
    bench.submit(kept)
    claimed = claim(bench, kept)
    assert claimed is not None and claimed.request.id == kept.id
    stored = bench.repository.get(lost.id)
    assert stored.state is CommandState.REJECTED
    assert "client_request_unavailable" in repr(stored)


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
def test_an_endpoint_that_was_turned_off_sends_nothing_more(bench: Bench) -> None:
    waiting = app_request(bench, 5001)
    bench.submit(waiting)
    with bench.database.session() as session:
        row = session.get(VirtualNodeRow, ENDPOINT)
        assert row is not None
        row.enabled = False
    assert claim(bench, waiting) is None
    ended = bench.repository.ended(frozenset({waiting.id, "command-unknown"}))
    assert ended == {waiting.id: (CommandState.REJECTED, "virtual_node_disabled")}


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"target_node_id": SECOND_TARGET}, "other_target"),
        ({"can_send": False}, "app_sending_off"),
        ({"source_id": BROKER}, "virtual_node_disabled"),
    ],
)
def test_a_limited_or_moved_endpoint_ends_what_was_waiting(
    bench: Bench, change: dict[str, str | bool], reason: str
) -> None:
    waiting = app_request(bench, 5001)
    bench.submit(waiting)
    with bench.database.session() as session:
        row = session.get(VirtualNodeRow, ENDPOINT)
        assert row is not None
        for name, value in change.items():
            setattr(row, name, value)
    assert claim(bench, waiting) is None
    ended = bench.repository.ended(frozenset({waiting.id}))
    assert ended == {waiting.id: (CommandState.REJECTED, reason)}


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
def test_a_packet_id_is_sent_once_even_after_a_new_session(bench: Bench) -> None:
    first = app_request(bench, 5001)
    bench.submit(first)
    with pytest.raises(CommandError, match="duplicate_packet_id"):
        bench.submit(app_request(bench, 5001))
    assert claim(bench, first) is not None
    # The app repeats the packet after BunnyUI restarted.
    bench.replace_session()
    again = replace(app_request(bench, 5001), radio=bench.radio(generation=2))
    with pytest.raises(CommandError, match="duplicate_packet_id"):
        bench.submit(again)


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
def test_an_app_can_repeat_a_packet_that_never_left(bench: Bench) -> None:
    lost = app_request(bench, 5001)
    bench.submit(lost)
    assert claim(bench) is None
    assert bench.repository.get(lost.id).state is CommandState.REJECTED
    again = app_request(bench, 5001)
    bench.submit(again)
    claimed = claim(bench, again)
    assert claimed is not None and claimed.dispatch.packet_id == 5001


@pytest.mark.integration
@pytest.mark.usefixtures("endpoints")
def test_one_endpoint_cannot_fill_the_shared_queue(bench: Bench) -> None:
    for number in range(MAX_WAITING_CLIENT):
        bench.submit(app_request(bench, 6000 + number))
    with pytest.raises(CommandError, match="client_queue_full"):
        bench.submit(app_request(bench, 7000))
    bench.submit(app_request(bench, 7001, endpoint=OTHER_ENDPOINT))
    bench.submit(bench.request(target=SECOND_TARGET))
