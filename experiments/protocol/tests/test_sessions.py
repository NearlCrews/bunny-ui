"""Session safety, correlation, and bounded fake dispatch."""

from bunnyui_protocol_spike.fixtures import snapshot
from bunnyui_protocol_spike.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
)
from bunnyui_protocol_spike.sessions import SessionCoordinator


def text_request(packet_id: int = 0) -> mesh_pb2.ToRadio:
    request = mesh_pb2.ToRadio()
    request.packet.id = packet_id
    request.packet.to = 0xFFFFFFFF
    request.packet.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
    request.packet.decoded.payload = b"Synthetic fixture text"
    return request


def test_handshakes_share_snapshot_without_source_calls() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    for session, nonce in [("one", 123), ("two", 456)]:
        decision = coordinator.handle(
            session, mesh_pb2.ToRadio(want_config_id=nonce).SerializeToString()
        )
        assert decision.accepted
        assert decision.outbound is None
        assert decision.replies[-1].config_complete_id == nonce
    # There is no source/network callback in the handshake path.
    heartbeat = mesh_pb2.ToRadio()
    heartbeat.heartbeat.SetInParent()
    reply = coordinator.handle("one", heartbeat.SerializeToString())
    assert reply.replies[0].HasField("queueStatus")


def test_write_admin_and_proxy_requests_fail_closed() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    admin = admin_pb2.AdminMessage()
    admin.set_config.device.role = config_pb2.Config.DeviceConfig.ROUTER
    request = text_request(10)
    request.packet.decoded.portnum = portnums_pb2.ADMIN_APP
    request.packet.decoded.payload = admin.SerializeToString()
    rejected = coordinator.handle("one", request.SerializeToString())
    assert not rejected.accepted and rejected.outbound is None
    response = rejected.replies[0].packet.decoded
    assert response.request_id == 10
    assert (
        mesh_pb2.Routing.FromString(response.payload).error_reason
        == mesh_pb2.Routing.NOT_AUTHORIZED
    )
    proxy = mesh_pb2.ToRadio()
    proxy.mqttClientProxyMessage.topic = "fixture/topic"
    assert not coordinator.handle("one", proxy.SerializeToString()).accepted
    for payload in [b"", b"x" * 513, b"\xff", b"\xf8\x07\x01"]:
        assert not coordinator.handle("one", payload).accepted
    assert not coordinator.handle(
        "one", text_request(12).SerializeToString() + b"\xf8\x07\x01"
    ).accepted
    opaque = text_request(11)
    opaque.packet.encrypted = b"opaque"
    assert not coordinator.handle("one", opaque.SerializeToString()).accepted


def test_packet_ids_and_response_correlation_are_shared() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    first = coordinator.handle("one", text_request(44).SerializeToString())
    second = coordinator.handle("two", text_request().SerializeToString())
    assert first.outbound is not None and first.outbound.id == 44
    assert second.outbound is not None and second.outbound.id not in (0, 44)
    duplicate = coordinator.handle("two", text_request(44).SerializeToString())
    assert not duplicate.accepted
    ack = mesh_pb2.FromRadio()
    ack.packet.decoded.portnum = portnums_pb2.ROUTING_APP
    ack.packet.decoded.request_id = 44
    assert coordinator.recipients(ack, ("one", "two")) == ("one",)
    assert coordinator.recipients(ack, ("one", "two")) == ()
    queue = mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(mesh_packet_id=second.outbound.id))
    assert coordinator.recipients(queue, ("one", "two")) == ("two",)
    coordinator.close("two")
    assert coordinator.recipients(queue, ("one", "two")) == ()


def test_radio_text_echo_is_delivered_once_to_both_sessions() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    echo = mesh_pb2.FromRadio(packet=text_request(99).packet)
    assert coordinator.recipients(echo, ("one", "two")) == ("one", "two")
    assert coordinator.recipients(echo, ("one", "two")) == ()
    config = mesh_pb2.FromRadio()
    config.config.network.wifi_psk = "fixture-not-forwarded"
    assert coordinator.recipients(config, ("one", "two")) == ()


def test_correlation_capacity_expiration_and_database_outage() -> None:
    now = [0.0]
    coordinator = SessionCoordinator(
        snapshot(), clock=lambda: now[0], capacity=1, correlation_ttl=5
    )
    assert coordinator.handle("one", text_request(1).SerializeToString()).accepted
    assert not coordinator.handle("two", text_request(2).SerializeToString()).accepted
    now[0] = 6
    assert coordinator.handle("two", text_request(2).SerializeToString()).accepted
    coordinator.recording_available = False
    assert not coordinator.handle("one", text_request(3).SerializeToString()).accepted
    assert coordinator.handle(
        "one", mesh_pb2.ToRadio(want_config_id=1).SerializeToString()
    ).accepted
    coordinator.online = False
    assert not coordinator.handle(
        "one", mesh_pb2.ToRadio(want_config_id=2).SerializeToString()
    ).accepted


def test_client_identity_and_signature_cannot_be_forwarded() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    request = text_request(10)
    setattr(request.packet, "from", 0xDEADBEEF)
    request.packet.decoded.xeddsa_signature = b"fixture-forged-signature"
    request.packet.public_key = b"fixture-claimed-public-key"
    request.packet.xeddsa_signed = True
    decision = coordinator.handle("one", request.SerializeToString())
    assert decision.outbound is not None
    assert getattr(decision.outbound, "from") == 0
    assert not decision.outbound.decoded.xeddsa_signature
    assert not decision.outbound.public_key
    assert not decision.outbound.xeddsa_signed


def test_client_notification_replies_are_private_and_presence_is_preserved() -> None:
    coordinator = SessionCoordinator(snapshot(), clock=lambda: 0)
    assert coordinator.handle("one", text_request(41).SerializeToString()).accepted
    assert coordinator.handle("two", text_request(42).SerializeToString()).accepted
    sessions = ("one", "two")
    for packet_id, expected in [(41, ("one",)), (42, ("two",)), (99, ()), (0, ())]:
        message = mesh_pb2.FromRadio()
        message.clientNotification.reply_id = packet_id
        decoded = mesh_pb2.FromRadio.FromString(message.SerializeToString())
        assert decoded.clientNotification.HasField("reply_id")
        assert coordinator.recipients(decoded, sessions) == expected
    unsolicited = mesh_pb2.FromRadio()
    unsolicited.clientNotification.SetInParent()
    assert not unsolicited.clientNotification.HasField("reply_id")
    assert coordinator.recipients(unsolicited, sessions) == sessions
    departed = mesh_pb2.FromRadio()
    departed.clientNotification.reply_id = 41
    assert coordinator.recipients(departed, ("two",)) == ()
    coordinator.close("one")
    assert coordinator.recipients(departed, sessions) == ()
