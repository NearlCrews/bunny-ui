"""PhoneAPI diagnostics preserve the physical sender and reject cached response claims."""

from dataclasses import replace
from typing import cast

import pytest
from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    ChannelMessage,
    CommandError,
    Operation,
)
from bunnyui.domain.commands import (
    Command,
    CommandAnswer,
    CommandState,
    EvidenceKind,
    record_evidence,
)
from bunnyui.domain.ingestion import NeighborEntry
from bunnyui.storage.command_codec import decode_evidence, encode_evidence
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.command_wire import command_evidence, encode_command
from bunnyui_meshtastic.generated.meshtastic import (
    config_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)

from backend.tests.commands.test_command_domain import (
    GENERATION,
    NOW,
    PACKET,
    RADIO_ID,
    TARGET_ID,
    mqtt_request,
    pacing,
    queued,
    request,
    send,
    sent,
    target,
)
from backend.tests.direct.test_session import LOCAL, complete, consume, identify, ready


@pytest.mark.parametrize(
    "operation,port",
    [
        (Operation.TRACEROUTE, portnums_pb2.TRACEROUTE_APP),
        (Operation.REQUEST_NODE_INFO, portnums_pb2.NODEINFO_APP),
        (Operation.REQUEST_POSITION, portnums_pb2.POSITION_APP),
        (Operation.REQUEST_TELEMETRY, portnums_pb2.TELEMETRY_APP),
        (Operation.REQUEST_NEIGHBOR_INFO, portnums_pb2.NEIGHBORINFO_APP),
    ],
)
def test_wire_request_uses_only_committed_dispatch_and_actual_sender(
    operation: Operation,
    port: int,
) -> None:
    command = sent(request(operation=operation))
    wire = encode_command(command)
    frame = mesh_pb2.ToRadio.FromString(wire)
    assert len(wire) < 512 and frame.WhichOneof("payload_variant") == "packet"
    assert getattr(frame.packet, "from") == int(RADIO_ID[1:], 16)
    assert frame.packet.to == int(TARGET_ID[1:], 16) and frame.packet.id == PACKET
    assert frame.packet.hop_limit == 3 and frame.packet.want_ack
    assert frame.packet.decoded.portnum == port and frame.packet.decoded.want_response
    assert not frame.packet.decoded.xeddsa_signature
    with pytest.raises(CommandError, match="command_not_dispatched"):
        encode_command(queued())


def channel_message(operation: Operation, text: str | None) -> Command:
    value = request(
        operation=operation,
        target=target(native_id=BROADCAST_ID, broadcast=True),
        channel_index=2,
        message=ChannelMessage(4242, text),
    )
    return send(queued(value), pacing=pacing(target_id=BROADCAST_ID))[0]


@pytest.mark.parametrize(
    "operation,emoji", [(Operation.CHANNEL_TAPBACK, 1), (Operation.CHANNEL_REPLY, 0)]
)
def test_a_channel_message_is_one_broadcast_that_answers_one_packet(
    operation: Operation, emoji: int
) -> None:
    frame = mesh_pb2.ToRadio.FromString(encode_command(channel_message(operation, "👍")))
    packet = frame.packet
    assert (packet.to, packet.channel, packet.id) == (0xFFFFFFFF, 2, PACKET)
    # The radio repeats a broadcast that wants an acknowledgment, so this one never does.
    assert not packet.want_ack and not packet.decoded.want_response
    assert packet.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
    assert (packet.decoded.reply_id, packet.decoded.emoji) == (4242, emoji)
    assert packet.decoded.payload.decode() == "👍"


def test_a_channel_message_without_its_text_is_never_sent() -> None:
    with pytest.raises(CommandError, match="message_text_unavailable"):
        encode_command(channel_message(Operation.CHANNEL_TAPBACK, None))


def reply_packet(port: portnums_pb2.PortNum = portnums_pb2.POSITION_APP) -> mesh_pb2.MeshPacket:
    value = mesh_pb2.MeshPacket(id=900, to=int(RADIO_ID[1:], 16))
    setattr(value, "from", int(TARGET_ID[1:], 16))
    value.decoded.portnum = port
    value.decoded.request_id = PACKET
    value.decoded.payload = mesh_pb2.Position(
        latitude_i=420000000,
        longitude_i=-830000000,
        precision_bits=32,
    ).SerializeToString()
    return value


def _facts(packet: mesh_pb2.MeshPacket, *, cached: bool = False, verified: bool = True):
    result = decode_packet(
        packet,
        NOW,
        receiver_id=int(RADIO_ID[1:], 16),
        channel="fictional",
        decoded_by_radio=True,
    )
    observations = (
        ()
        if result.observation is None
        else (replace(result.observation, ingest_class="device_cache" if cached else "live"),)
    )
    return command_evidence(
        mesh_pb2.FromRadio(packet=packet).SerializeToString(),
        observations,
        source_id="radio-source",
        generation=GENERATION,
        network_id="net-a",
        physical_id=RADIO_ID,
        received_at=NOW,
        session_verified=verified,
    )


@pytest.mark.parametrize("routing", [False, True])
def test_mqtt_reply_and_self_ack_preserve_broker_provenance(routing: bool) -> None:
    packet = reply_packet(portnums_pb2.ROUTING_APP if routing else portnums_pb2.POSITION_APP)
    packet.via_mqtt = True
    packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_MQTT
    if routing:
        setattr(packet, "from", int(RADIO_ID[1:], 16))
        packet.decoded.payload = mesh_pb2.Routing(
            error_reason=mesh_pb2.Routing.NONE
        ).SerializeToString()
    evidence = _facts(packet)
    assert evidence is not None and evidence.via_mqtt
    result = record_evidence(sent(mqtt_request(operation=Operation.REQUEST_POSITION)), evidence)
    assert result.command.state is (
        CommandState.BROKER_ACCEPTED if routing else CommandState.COMPLETED
    )


def test_only_matching_live_decoded_response_completes_diagnostic() -> None:
    command = sent(request(operation=Operation.REQUEST_POSITION))
    evidence = _facts(reply_packet())
    assert evidence is not None and evidence.packet_type == "position"
    assert evidence.authenticity != "public_key_verified"
    assert record_evidence(command, evidence).command.state is CommandState.COMPLETED
    assert _facts(reply_packet(), cached=True) is None
    assert _facts(reply_packet(), verified=False) is None
    wrong = reply_packet()
    wrong.decoded.request_id += 1
    mismatch = _facts(wrong)
    assert mismatch is not None
    assert record_evidence(command, mismatch).command == command


def test_local_self_ack_never_claims_diagnostic_completion() -> None:
    packet = mesh_pb2.MeshPacket(id=900, to=int(RADIO_ID[1:], 16))
    setattr(packet, "from", int(RADIO_ID[1:], 16))
    packet.decoded.CopyFrom(
        mesh_pb2.Data(
            portnum=portnums_pb2.ROUTING_APP,
            request_id=PACKET,
            payload=mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE).SerializeToString(),
        )
    )
    evidence = _facts(packet)
    assert evidence is not None and evidence.kind is EvidenceKind.ROUTING_ACK
    command = sent()
    assert record_evidence(command, evidence).command.state is CommandState.DISPATCHED


def test_missing_request_id_unknown_error_or_malformed_frame_is_not_evidence() -> None:
    reply = reply_packet()
    reply.decoded.request_id = 0
    assert _facts(reply) is None
    assert (
        command_evidence(
            b"\xff",
            (),
            source_id="radio-source",
            generation=GENERATION,
            network_id="net-a",
            physical_id=RADIO_ID,
            received_at=NOW,
            session_verified=True,
        )
        is None
    )
    routing = reply_packet(portnums_pb2.ROUTING_APP)
    setattr(routing, "from", int(RADIO_ID[1:], 16))
    routing.decoded.payload = mesh_pb2.Routing(
        error_reason=cast(mesh_pb2.Routing.Error, 1000)
    ).SerializeToString()
    assert _facts(routing) is None


def test_only_bounded_lora_command_metadata_survives_configuration() -> None:
    session = ready()
    assert session.command_hop_limit is None and session.command_tx_enabled is None
    consume(
        session,
        mesh_pb2.FromRadio(
            config=config_pb2.Config(
                lora=config_pb2.Config.LoRaConfig(hop_limit=3, tx_enabled=True),
            )
        ),
    )
    assert session.command_hop_limit == 3 and session.command_tx_enabled is True
    probe = mesh_pb2.ToRadio.FromString(session.probe())
    assert session.command_hop_limit is None and session.command_tx_enabled is None
    identify(session)
    consume(
        session,
        mesh_pb2.FromRadio(
            config=config_pb2.Config(
                lora=config_pb2.Config.LoRaConfig(hop_limit=8, tx_enabled=False),
            )
        ),
    )
    complete(session, probe.want_config_id)
    assert session.node_id == LOCAL and session.ready
    assert session.command_hop_limit is None and session.command_tx_enabled is False


def test_a_reply_keeps_what_the_radio_said_without_its_place() -> None:
    position = _facts(reply_packet())
    assert position is not None
    assert position.answer == CommandAnswer(has_position=True)

    heard = reply_packet(portnums_pb2.NEIGHBORINFO_APP)
    heard.decoded.payload = mesh_pb2.NeighborInfo(
        node_id=int(TARGET_ID[1:], 16),
        neighbors=[{"node_id": 7, "snr": 9.0}, {"node_id": 8, "snr": -16.5}],
    ).SerializeToString()
    neighbors = _facts(heard)
    assert neighbors is not None
    answer = CommandAnswer(neighbors=(NeighborEntry(7, 9.0), NeighborEntry(8, -16.5)))
    assert neighbors.answer == answer
    stored = encode_evidence(neighbors)
    assert decode_evidence(stored) == neighbors
    # A stored reply from before BunnyUI kept the answer still loads.
    del stored["answer"]
    assert decode_evidence(stored).answer is None

    named = reply_packet(portnums_pb2.NODEINFO_APP)
    named.decoded.payload = mesh_pb2.User(id=TARGET_ID, long_name="Dune").SerializeToString()
    evidence = _facts(named)
    assert evidence is not None and evidence.answer == CommandAnswer(name="Dune")

    charge = reply_packet(portnums_pb2.TELEMETRY_APP)
    charge.decoded.payload = telemetry_pb2.Telemetry(
        device_metrics={"battery_level": 72}
    ).SerializeToString()
    values = _facts(charge)
    assert values is not None and values.answer is not None
    assert [(item.name, item.unit) for item in values.answer.telemetry] == [("battery_level", "1")]
    assert decode_evidence(encode_evidence(values)) == values


def test_only_a_reply_that_is_no_route_has_an_answer() -> None:
    evidence = _facts(reply_packet())
    assert evidence is not None
    with pytest.raises(CommandError, match="invalid_command_answer"):
        replace(evidence, packet_type="traceroute")
