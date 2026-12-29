"""Every request of an untrusted app has one decided result."""

from dataclasses import replace
from typing import Any

import pytest
from bunnyui.domain.command_routing import Operation, TelemetryKind
from bunnyui_meshtastic.client_administration import StoredSettings, encode_administration
from bunnyui_meshtastic.client_requests import (
    BROADCAST,
    Accepted,
    Administration,
    Handshake,
    Heartbeat,
    Leave,
    Reading,
    Refused,
    Transmission,
    UnreadableRequest,
    read_request,
)
from bunnyui_meshtastic.client_snapshot import ClientSnapshot
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)

from .test_client_snapshot import PEER, SECRETS, capture, owned_handshake

ERROR = mesh_pb2.Routing


@pytest.fixture
def snapshot() -> ClientSnapshot:
    return capture(owned_handshake())


def sent(
    snapshot: ClientSnapshot,
    port: int,
    payload: bytes = b"",
    *,
    to: int = PEER,
    data: dict[str, Any] | None = None,
    **fields: Any,
) -> bytes:
    packet = mesh_pb2.MeshPacket(id=0x1234, to=to, want_ack=True, **fields)
    packet.decoded.portnum = port  # type: ignore[assignment]
    packet.decoded.payload = payload
    for name, value in (data or {}).items():
        setattr(packet.decoded, name, value)
    return mesh_pb2.ToRadio(packet=packet).SerializeToString()


def admin(
    snapshot: ClientSnapshot, message: admin_pb2.AdminMessage, to: int | None = None
) -> bytes:
    return sent(
        snapshot,
        portnums_pb2.ADMIN_APP,
        message.SerializeToString(),
        to=snapshot.own_node if to is None else to,
    )


def test_session_messages_are_answered_without_the_radio() -> None:
    assert read_request(
        mesh_pb2.ToRadio(want_config_id=69420).SerializeToString(), None
    ) == Handshake(69420)
    for nonce in (0, 1, 7):
        beat = mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat(nonce=nonce))
        assert read_request(beat.SerializeToString(), None) == Heartbeat()
    assert read_request(mesh_pb2.ToRadio(disconnect=True).SerializeToString(), None) == Leave()
    with pytest.raises(UnreadableRequest):
        read_request(b"\xff\xff\xff", None)


def test_texts_keep_the_choices_of_the_app(snapshot: ClientSnapshot) -> None:
    channel = read_request(
        sent(snapshot, portnums_pb2.TEXT_MESSAGE_APP, "Hello ⚓".encode(), to=BROADCAST), snapshot
    )
    assert channel == Transmission(
        Operation.CHANNEL_TEXT, BROADCAST, 0x1234, 0, want_ack=True, text="Hello ⚓"
    )
    direct = read_request(
        sent(
            snapshot,
            portnums_pb2.TEXT_MESSAGE_APP,
            b"Private",
            pki_encrypted=True,
            public_key=b"k" * 32,
            data={"reply_id": 55, "emoji": 1},
        ),
        snapshot,
    )
    assert direct == Transmission(
        Operation.DIRECT_TEXT,
        PEER,
        0x1234,
        0,
        want_ack=True,
        text="Private",
        reply_to=55,
        tapback=True,
        pki_encrypted=True,
        target_key=(b"k" * 32).hex(),
    )
    assert "Private" not in repr(direct)


def test_an_app_can_lower_the_hop_limit_but_not_raise_it() -> None:
    messages = owned_handshake()
    lora = next(item.config.lora for item in messages if item.config.HasField("lora"))
    lora.hop_limit = 3
    snapshot = capture(messages)
    limits: list[int | None] = []
    for limit in (0, 1, 3, 7):
        request = read_request(
            sent(snapshot, portnums_pb2.TEXT_MESSAGE_APP, b"x", hop_limit=limit), snapshot
        )
        assert isinstance(request, Transmission)
        limits.append(request.hop_limit)
    assert limits == [None, 1, None, None]


@pytest.mark.parametrize(
    ("port", "operation"),
    [
        (portnums_pb2.TRACEROUTE_APP, Operation.TRACEROUTE),
        (portnums_pb2.NODEINFO_APP, Operation.REQUEST_NODE_INFO),
        (portnums_pb2.POSITION_APP, Operation.REQUEST_POSITION),
        (portnums_pb2.NEIGHBORINFO_APP, Operation.REQUEST_NEIGHBOR_INFO),
    ],
)
def test_requests_map_to_known_operations_without_the_apps_payload(
    snapshot: ClientSnapshot, port: int, operation: Operation
) -> None:
    raw = sent(snapshot, port, b"phone location", data={"want_response": True})
    request = read_request(raw, snapshot)
    assert request == Transmission(operation, PEER, 0x1234, 0, want_ack=True)
    # The same port without a question would announce the phone's own data.
    announced = read_request(sent(snapshot, port, b"phone location"), snapshot)
    assert isinstance(announced, Refused) and announced.kind.endswith("_announcement")


def test_a_telemetry_request_names_its_measurement(snapshot: ClientSnapshot) -> None:
    wanted = telemetry_pb2.Telemetry()
    wanted.environment_metrics.SetInParent()
    raw = sent(
        snapshot,
        portnums_pb2.TELEMETRY_APP,
        wanted.SerializeToString(),
        data={"want_response": True},
    )
    request = read_request(raw, snapshot)
    assert isinstance(request, Transmission)
    assert request.telemetry is TelemetryKind.ENVIRONMENT


def refusal(raw: bytes, snapshot: ClientSnapshot | None, **options: Any) -> tuple[str, int]:
    request = read_request(raw, snapshot, **options)
    assert isinstance(request, Refused), request
    return request.kind, request.error


def test_refused_requests_name_their_kind_and_error(snapshot: ClientSnapshot) -> None:
    text = portnums_pb2.TEXT_MESSAGE_APP
    cases = [
        (sent(snapshot, text, b"x" * 234), "message_too_long", ERROR.TOO_LARGE),
        (sent(snapshot, text, b"\xff"), "unreadable_message", ERROR.BAD_REQUEST),
        (sent(snapshot, text, b"hello\0world"), "unreadable_message", ERROR.BAD_REQUEST),
        (sent(snapshot, text, b"x", to=snapshot.own_node), "own_radio_message", ERROR.BAD_REQUEST),
        (sent(snapshot, text, b"x", channel=7), "unknown_channel", ERROR.NO_CHANNEL),
        (sent(snapshot, portnums_pb2.WAYPOINT_APP), "waypoint", ERROR.NOT_AUTHORIZED),
        (sent(snapshot, portnums_pb2.ROUTING_APP), "routing", ERROR.NOT_AUTHORIZED),
        (sent(snapshot, 499), "unknown_port", ERROR.NOT_AUTHORIZED),
    ]
    for raw, kind, error in cases:
        assert refusal(raw, snapshot) == (kind, error)
    forged = mesh_pb2.ToRadio.FromString(sent(snapshot, text, b"x"))
    setattr(forged.packet, "from", PEER)
    assert refusal(forged.SerializeToString(), snapshot)[0] == "other_sender"
    sealed = mesh_pb2.ToRadio(packet=mesh_pb2.MeshPacket(id=1, to=PEER, encrypted=b"opaque"))
    assert refusal(sealed.SerializeToString(), snapshot)[0] == "encrypted_packet"
    proxy = mesh_pb2.ToRadio(mqttClientProxyMessage=mesh_pb2.MqttClientProxyMessage(topic="t"))
    assert refusal(proxy.SerializeToString(), snapshot)[0] == "mqtt_proxy"
    transfer = mesh_pb2.ToRadio()
    transfer.xmodemPacket.SetInParent()
    assert refusal(transfer.SerializeToString(), snapshot)[0] == "file_transfer"
    assert refusal(b"", snapshot)[0] == "unknown_message"
    assert refusal(sent(snapshot, text, b"x"), None) == ("radio_unavailable", ERROR.NO_INTERFACE)


def test_every_administration_variant_is_refused_or_answered_by_default(
    snapshot: ClientSnapshot,
) -> None:
    answered: set[str] = set()
    for field in admin_pb2.AdminMessage.DESCRIPTOR.oneofs_by_name["payload_variant"].fields:
        message = admin_pb2.AdminMessage()
        if field.message_type is not None:
            getattr(message, field.name).SetInParent()
        else:
            setattr(message, field.name, "x" if field.type == field.TYPE_STRING else 1)
        request = read_request(admin(snapshot, message), snapshot)
        if isinstance(request, Refused):
            assert request.error == ERROR.NOT_AUTHORIZED
        else:
            assert isinstance(request, Accepted | Reading), field.name
            answered.add(field.name)
        remote = read_request(admin(snapshot, message, PEER), snapshot, administration=True)
        assert isinstance(remote, Refused) and remote.kind == "remote_administration"
    assert answered == {
        "set_time_only",
        "get_owner_request",
        "get_channel_request",
        "get_config_request",
        "get_module_config_request",
        "get_device_metadata_request",
        "get_ui_config_request",
        "get_device_connection_status_request",
    }


def test_emulated_readings_come_from_the_redacted_snapshot(snapshot: ClientSnapshot) -> None:
    sections: set[str] = set()
    for value in admin_pb2.AdminMessage.ConfigType.DESCRIPTOR.values:
        request = read_request(
            admin(snapshot, admin_pb2.AdminMessage(get_config_request=value.number)),  # type: ignore[arg-type]
            snapshot,
        )
        assert isinstance(request, Reading)
        assert not [item for item in SECRETS if item in request.answer.SerializeToString()]
        section = request.answer.get_config_response.WhichOneof("payload_variant")
        assert section is not None
        assert value.name.removesuffix("_CONFIG").lower() == section.replace("_", "")
        sections.add(section)
    assert "security" in sections
    mqtt = read_request(
        admin(snapshot, admin_pb2.AdminMessage(get_module_config_request="MQTT_CONFIG")), snapshot
    )
    assert isinstance(mqtt, Reading)
    config = mqtt.answer.get_module_config_response.mqtt
    assert not config.password and not config.proxy_to_client_enabled
    channel = read_request(admin(snapshot, admin_pb2.AdminMessage(get_channel_request=1)), snapshot)
    assert isinstance(channel, Reading)
    assert channel.answer.get_channel_response.index == 0
    status = read_request(
        admin(snapshot, admin_pb2.AdminMessage(get_device_connection_status_request=True)), snapshot
    )
    assert isinstance(status, Reading)
    # The app gets an answer, and the answer holds no address of the radio.
    assert status.answer.HasField("get_device_connection_status_response")
    assert not status.answer.get_device_connection_status_response.ByteSize()


def test_a_routed_endpoint_reaches_only_its_target(snapshot: ClientSnapshot) -> None:
    trace = sent(snapshot, portnums_pb2.TRACEROUTE_APP, data={"want_response": True})
    assert isinstance(read_request(trace, snapshot, target=PEER), Transmission)
    other = sent(snapshot, portnums_pb2.TRACEROUTE_APP, to=0x87654321, data={"want_response": True})
    assert refusal(other, snapshot, target=PEER)[0] == "other_target"
    channel = sent(snapshot, portnums_pb2.TEXT_MESSAGE_APP, b"x", to=BROADCAST)
    assert refusal(channel, snapshot, target=PEER)[0] == "other_target"


def test_allowed_administration_still_refuses_keys_and_resets(snapshot: ClientSnapshot) -> None:
    allowed: set[str] = set()
    for field in admin_pb2.AdminMessage.DESCRIPTOR.oneofs_by_name["payload_variant"].fields:
        message = admin_pb2.AdminMessage()
        if field.name == "set_config":
            message.set_config.network.SetInParent()
        elif field.name == "set_module_config":
            message.set_module_config.mqtt.SetInParent()
        elif field.message_type is not None:
            getattr(message, field.name).SetInParent()
        else:
            setattr(message, field.name, "x" if field.type == field.TYPE_STRING else 1)
        request = read_request(admin(snapshot, message), snapshot, administration=True)
        if isinstance(request, Administration):
            allowed.add(request.kind)
    assert allowed == {
        "set_owner",
        "set_config",
        "set_module_config",
        "set_channel",
        "begin_edit_settings",
        "commit_edit_settings",
    }
    for section in ("security", "sessionkey", "device_ui"):
        message = admin_pb2.AdminMessage()
        getattr(message.set_config, section).SetInParent()
        kind = refusal(admin(snapshot, message), snapshot, administration=True)[0]
        assert kind == f"set_{section}_config"


def stored() -> StoredSettings:
    result = StoredSettings()
    for message in owned_handshake():
        result.add(message)
    result.complete()
    return result


def test_saving_a_redacted_section_keeps_the_stored_secret(snapshot: ClientSnapshot) -> None:
    # An app edits exactly what it received, and saves the whole section.
    originals = {
        item.config.WhichOneof("payload_variant"): item.config
        for item in owned_handshake()
        if item.HasField("config")
    }
    shown = next(
        item.config for item in snapshot.messages("config") if item.config.HasField("network")
    )
    write = admin_pb2.AdminMessage(set_config=shown, session_passkey=b"from-bunnyui")
    write.set_config.network.ntp_server = "time.example"
    merged = stored().merge(write)
    assert merged is not None and not merged.session_passkey
    network = merged.set_config.network
    assert network.ntp_server == "time.example"
    assert network.wifi_psk == originals["network"].network.wifi_psk == "fixture-wifi-password"

    module = next(
        item.moduleConfig
        for item in snapshot.messages("moduleConfig")
        if item.moduleConfig.HasField("mqtt")
    )
    save = admin_pb2.AdminMessage(set_module_config=module)
    merged = stored().merge(save)
    assert merged is not None
    assert merged.set_module_config.mqtt.password == "fixture-mqtt-password"
    assert merged.set_module_config.mqtt.proxy_to_client_enabled

    save.set_module_config.mqtt.password = "replacement"
    merged = stored().merge(save)
    assert merged is not None and merged.set_module_config.mqtt.password == "replacement"


def test_a_second_save_keeps_a_password_that_was_just_changed(snapshot: ClientSnapshot) -> None:
    shown = next(
        item.config for item in snapshot.messages("config") if item.config.HasField("network")
    )
    first = admin_pb2.AdminMessage(set_config=shown)
    first.set_config.network.wifi_psk = "a-new-password"
    blank = admin_pb2.AdminMessage(set_config=shown)

    def restored(settings: StoredSettings) -> str | None:
        merged = settings.merge(blank)
        return merged.set_config.network.wifi_psk if merged is not None else None

    def read(settings: StoredSettings) -> None:
        for message in owned_handshake():
            settings.add(message)
        settings.complete()

    # A reading that was in progress shows the older value, and the next one is current.
    settings = stored()
    settings.written(first, known=True, reading=True)
    assert restored(settings) == "a-new-password"
    read(settings)
    assert restored(settings) == "a-new-password"
    read(settings)
    assert restored(settings) == "fixture-wifi-password"

    # Nobody knows the value after an uncertain write, so BunnyUI does not guess.
    settings = stored()
    settings.written(first, known=False, reading=True)
    assert restored(settings) is None
    read(settings)
    assert restored(settings) is None
    read(settings)
    assert restored(settings) == "fixture-wifi-password"


def test_a_redacted_section_without_its_stored_value_is_not_written(
    snapshot: ClientSnapshot,
) -> None:
    write = admin_pb2.AdminMessage()
    write.set_config.bluetooth.enabled = True
    empty = StoredSettings()
    assert empty.merge(write) is None
    # An interrupted reading does not count as the radio's configuration.
    for message in owned_handshake():
        empty.add(message)
    assert empty.merge(write) is None
    other = admin_pb2.AdminMessage()
    other.set_config.lora.hop_limit = 4
    assert empty.merge(other) == other


def test_an_administration_write_drops_unknown_fields_at_every_level() -> None:
    unknown = bytes.fromhex("c23e03616263")
    change = admin_pb2.AdminMessage()
    change.set_config.power.is_power_saving = True
    known = change.SerializeToString()
    change.set_config.power.MergeFromString(unknown)
    change.MergeFromString(unknown)
    merged = StoredSettings().merge(change)
    assert merged is not None and merged.SerializeToString() == known


def test_an_administration_write_is_addressed_to_the_connected_radio() -> None:
    message = admin_pb2.AdminMessage(begin_edit_settings=True)
    packet = mesh_pb2.ToRadio.FromString(encode_administration(PEER, 9, message)).packet
    assert (packet.to, getattr(packet, "from"), packet.id) == (PEER, 0, 9)
    assert packet.decoded.portnum == portnums_pb2.ADMIN_APP


def test_the_time_zone_that_an_app_writes_by_itself_is_refused_quietly(
    snapshot: ClientSnapshot,
) -> None:
    (device,) = [
        item.config for item in snapshot.messages("config") if item.config.HasField("device")
    ]
    message = admin_pb2.AdminMessage(set_config=device)
    message.set_config.device.tzdef = "EST5EDT,M3.2.0,M11.1.0"
    request = read_request(admin(snapshot, message), snapshot)
    assert isinstance(request, Refused) and not request.recorded
    message.set_config.device.role = config_pb2.Config.DeviceConfig.ROUTER
    request = read_request(admin(snapshot, message), snapshot)
    assert isinstance(request, Refused) and request.recorded


def test_refusals_never_hold_content(snapshot: ClientSnapshot) -> None:
    raw = sent(snapshot, portnums_pb2.WAYPOINT_APP, b"private waypoint")
    request = read_request(raw, snapshot)
    assert isinstance(request, Refused)
    assert request == replace(request, kind="waypoint")
    assert "private" not in repr(request)
