"""A fake broker and one physical gateway writer establish conduit boundaries."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Self

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.mqtt_proxy import FirmwareMqtt, broker_authority
from bunnyui.domain.sources import SourceError
from bunnyui.runtime import radio_mqtt_proxy
from bunnyui.runtime.radio_mqtt_proxy import RadioMqttProxy
from bunnyui_meshtastic.generated.meshtastic import (
    config_pb2,
    mesh_pb2,
    module_config_pb2,
    mqtt_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_mqtt import proxy as proxy_module
from bunnyui_meshtastic_mqtt.proxy import FirmwareProxy, ProxyError, ProxyPolicy

RADIO = "!12345678"
TARGET = 0x87654321
FIRMWARE = FirmwareMqtt(
    True,
    True,
    True,
    True,
    "broker.invalid:8883",
    "fictional/root",
    "fixture-user",
    "fixture-password",
)
POLICY = ProxyPolicy(
    RADIO, FIRMWARE, "broker.invalid:8883", frozenset({"Fictional"}), frozenset({"Fictional"})
)


def envelope(
    *,
    gateway: str = RADIO,
    channel: str = "Fictional",
    origin: int = int(RADIO[1:], 16),
    decoded: bool = False,
) -> bytes:
    packet = mesh_pb2.MeshPacket(id=42, to=TARGET)
    setattr(packet, "from", origin)
    if decoded:
        packet.decoded.payload = b"not-encrypted"
    else:
        packet.encrypted = b"fixture-ciphertext"
    return mqtt_pb2.ServiceEnvelope(
        packet=packet, channel_id=channel, gateway_id=gateway
    ).SerializeToString()


def uplink(
    payload: bytes | None = None, *, topic: str | None = None, retained: bool = False
) -> bytes:
    return mesh_pb2.FromRadio(
        mqttClientProxyMessage=mesh_pb2.MqttClientProxyMessage(
            topic=topic or "fictional/root/2/e/Fictional/" + RADIO,
            data=envelope() if payload is None else payload,
            retained=retained,
        )
    ).SerializeToString()


@pytest.mark.parametrize(
    "address",
    [
        "https://broker.invalid",
        "user:pass@broker.invalid",
        "broker.invalid/path",
        "broker.invalid?token=private",
        "broker.invalid#x",
        "broker.invalid:0",
        "broker.invalid:65536",
    ],
)
def test_approved_authority_rejects_urls_and_credentials(address: str) -> None:
    with pytest.raises(SourceError):
        broker_authority(address, tls=True)


def test_source_proxy_requires_explicit_authority_and_defaults_off() -> None:
    settings = DirectSettings("Fixture", "network-a", "tcp", "radio.invalid", RADIO)
    assert not settings.mqtt_proxy_enabled and not settings.mqtt_command_radio
    with pytest.raises(SourceError, match="proxy_broker_required"):
        replace(settings, mqtt_proxy_enabled=True)


def configured_session(
    *, encryption: bool = True, proxy: bool = True, retain: bool = True
) -> RadioSession:
    session = RadioSession(RADIO, nonce_factory=lambda: 42, retain_mqtt=retain)
    session.start()
    configure(session, 42, encryption=encryption, proxy=proxy)
    return session


def configure(
    session: RadioSession,
    nonce: int,
    *,
    encryption: bool = True,
    proxy: bool = True,
    root: str = "fictional/root",
) -> None:
    """Answer one configuration request completely."""
    now = datetime(2026, 12, 24, tzinfo=UTC)
    for value in (
        mesh_pb2.FromRadio(my_info={"my_node_num": int(RADIO[1:], 16)}),
        mesh_pb2.FromRadio(metadata={"firmware_version": "2.8.3.65961e2"}),
        mesh_pb2.FromRadio(
            config=config_pb2.Config(
                lora=config_pb2.Config.LoRaConfig(
                    hop_limit=3,
                    tx_enabled=True,
                    use_preset=True,
                    modem_preset=config_pb2.Config.LoRaConfig.LONG_MODERATE,
                )
            )
        ),
        mesh_pb2.FromRadio(
            config=config_pb2.Config(network=config_pb2.Config.NetworkConfig(wifi_enabled=True))
        ),
        mesh_pb2.FromRadio(
            channel={
                "index": 0,
                "role": 1,
                "settings": {"uplink_enabled": True, "downlink_enabled": True},
            }
        ),
        mesh_pb2.FromRadio(
            moduleConfig=module_config_pb2.ModuleConfig(
                mqtt=module_config_pb2.ModuleConfig.MQTTConfig(
                    enabled=True,
                    encryption_enabled=encryption,
                    proxy_to_client_enabled=proxy,
                    tls_enabled=True,
                    address="broker.invalid:8883",
                    root=root,
                    username="fixture-user",
                    password="fixture-password",
                )
            )
        ),
        mesh_pb2.FromRadio(config_complete_id=nonce),
    ):
        session.consume(value.SerializeToString(), now)


def test_session_requires_encryption_verified_configuration_and_live_proxy() -> None:
    session = configured_session()
    assert session.mqtt_command_readiness(proxy_connected=False) == ((), "mqtt_proxy_unavailable")
    assert session.mqtt_command_readiness(proxy_connected=True) == ((0,), None)
    assert session.mqtt_channel_names() == {0: "LongMod"}
    session.probe()
    assert session.mqtt_command_readiness(proxy_connected=True) == (
        (),
        "mqtt_configuration_unverified",
    )
    assert session.mqtt_config is None and not session.mqtt_channels
    assert configured_session(encryption=False).mqtt_command_readiness(proxy_connected=True) == (
        (),
        "mqtt_encryption_required",
    )
    assert configured_session(proxy=False).mqtt_command_readiness(proxy_connected=False) == (
        (0,),
        None,
    )
    assert configured_session(retain=False).mqtt_config is None


def test_verified_mqtt_reply_has_no_invented_rf_metrics_and_stale_reply_is_cache() -> None:
    session = configured_session()
    now = datetime(2026, 12, 24, tzinfo=UTC)
    packet = mesh_pb2.MeshPacket(
        id=82,
        to=int(RADIO[1:], 16),
        via_mqtt=True,
        rx_time=int(now.timestamp()),
        transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_MQTT,
    )
    setattr(packet, "from", TARGET)
    packet.decoded.portnum = portnums_pb2.POSITION_APP
    packet.decoded.request_id = 42
    packet.decoded.payload = mesh_pb2.Position(
        latitude_i=420000000, longitude_i=-830000000
    ).SerializeToString()
    frame = mesh_pb2.FromRadio(packet=packet).SerializeToString()
    (value,) = session.consume(frame, now)
    assert value.ingest_class == "live" and value.via_mqtt
    assert value.rssi_dbm is None and value.snr_db is None
    (value,) = session.consume(frame, now + timedelta(minutes=1))
    assert value.ingest_class == "device_cache"


@pytest.mark.parametrize(
    "firmware,authority,code",
    [
        (
            replace(FIRMWARE, encryption=False),
            "broker.invalid:8883",
            "proxy_firmware_prerequisites",
        ),
        (replace(FIRMWARE, proxy=False), "broker.invalid:8883", "proxy_firmware_prerequisites"),
        (replace(FIRMWARE, tls=False), "broker.invalid:8883", "proxy_tls_required"),
        (FIRMWARE, "elsewhere.invalid:8883", "proxy_broker_mismatch"),
        (replace(FIRMWARE, root="fictional/+"), "broker.invalid:8883", "proxy_root_invalid"),
    ],
)
def test_policy_prerequisites(firmware: FirmwareMqtt, authority: str, code: str) -> None:
    with pytest.raises(ProxyError, match=code):
        replace(POLICY, firmware=firmware, approved_broker=authority)
    assert "fixture-password" not in repr(firmware)
    assert "fixture-user" not in repr(firmware)


def test_scoped_encrypted_bytes_pass_unchanged_in_both_directions() -> None:
    topic, payload = POLICY.uplink(uplink()) or ("", b"")
    assert payload == envelope()
    raw = POLICY.downlink(topic, payload, retained=False)
    frame = mesh_pb2.ToRadio.FromString(raw)
    assert frame.WhichOneof("payload_variant") == "mqttClientProxyMessage"
    assert frame.mqttClientProxyMessage.data == payload
    assert frame.mqttClientProxyMessage.topic == topic
    assert POLICY.subscriptions == ("fictional/root/2/e/Fictional/+", "fictional/root/2/e/PKI/+")


@pytest.mark.parametrize(
    "raw",
    [
        uplink(envelope(decoded=True)),
        uplink(envelope(gateway="!abcdef01")),
        uplink(envelope(channel="Other")),
        uplink(topic="other/root/2/e/Fictional/" + RADIO),
        uplink(topic="fictional/root/2/e/Fictional/+"),
        uplink(retained=True),
        uplink(b"\xff"),
        b"x" * 513,
        mesh_pb2.FromRadio(
            mqttClientProxyMessage={
                "topic": "fictional/root/2/e/Fictional/" + RADIO,
                "text": "arbitrary",
            }
        ).SerializeToString(),
    ],
)
def test_arbitrary_publish_requests_are_rejected(raw: bytes) -> None:
    with pytest.raises(ProxyError):
        POLICY.uplink(raw)


def test_downlink_disallows_other_channels_retained_and_plaintext() -> None:
    for topic, payload, retained in (
        ("fictional/root/2/e/Other/" + RADIO, envelope(channel="Other"), False),
        ("fictional/root/2/e/Fictional/" + RADIO, envelope(), True),
        ("fictional/root/2/e/Fictional/" + RADIO, envelope(decoded=True), False),
    ):
        with pytest.raises(ProxyError):
            POLICY.downlink(topic, payload, retained=retained)


def test_uplink_only_proxy_does_not_subscribe_or_accept_pki_downlinks() -> None:
    policy = replace(POLICY, downlinks=frozenset())
    assert policy.subscriptions == ()
    assert policy.uplink(uplink()) is not None
    with pytest.raises(ProxyError, match="proxy_topic_out_of_scope"):
        policy.downlink("fictional/root/2/e/PKI/" + RADIO, envelope(channel="PKI"), retained=False)


class FakeBroker:
    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.published: list[tuple[str, bytes, int, bool]] = []
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.arguments: dict[str, Any] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        self.closed = True

    async def subscribe(self, topic: str, qos: int) -> tuple[int, ...]:
        assert qos == 1
        self.subscribed.append(topic)
        return (1,)

    async def publish(
        self, topic: str, payload: bytes, *, qos: int, retain: bool, timeout: float
    ) -> None:
        assert timeout == 5
        self.published.append((topic, payload, qos, retain))

    @property
    def messages(self) -> FakeBroker:
        return self

    def __aiter__(self) -> FakeBroker:
        return self

    async def __anext__(self) -> Any:
        return await self.incoming.get()


class PhysicalWriter:
    def __init__(self) -> None:
        self.frames: list[bytes] = []

    async def write(self, payload: bytes) -> None:
        self.frames.append(payload)


async def eventually(condition: Any) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


async def _separate_session_publishes_only_firmware_envelopes_and_writes_owned_radio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, writer = FakeBroker(), PhysicalWriter()
    owned = True
    acks: list[tuple[int, int, int]] = []

    def client(**kwargs: Any) -> FakeBroker:
        broker.arguments = kwargs
        return broker

    monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
    proxy = FirmwareProxy(
        POLICY, lambda: owned, lambda packet, origin, target: acks.append((packet, origin, target))
    )
    task = asyncio.create_task(proxy.run(writer))
    try:
        await eventually(lambda: proxy.connected)
        proxy.offer(uplink())
        await eventually(lambda: len(acks) == 1)
        assert broker.published == [("fictional/root/2/e/Fictional/" + RADIO, envelope(), 1, False)]
        assert acks == [(42, int(RADIO[1:], 16), TARGET)]
        assert set(broker.subscribed) == set(POLICY.subscriptions)
        assert broker.arguments["username"] == FIRMWARE.username
        assert broker.arguments["identifier"].startswith("bunny-ui-proxy-")
        await broker.incoming.put(
            SimpleNamespace(
                topic="fictional/root/2/e/Fictional/" + RADIO,
                payload=envelope(),
                retain=True,
            )
        )
        await broker.incoming.put(
            SimpleNamespace(
                topic="fictional/root/2/e/Other/" + RADIO,
                payload=envelope(channel="Other"),
                retain=False,
            )
        )
        await eventually(lambda: proxy.dropped == 2)
        assert writer.frames == []
        await broker.incoming.put(
            SimpleNamespace(
                topic="fictional/root/2/e/Fictional/" + RADIO, payload=envelope(), retain=False
            )
        )
        await eventually(lambda: len(writer.frames) == 1)
        assert (
            mesh_pb2.ToRadio.FromString(writer.frames[0]).mqttClientProxyMessage.data == envelope()
        )
        owned = False
        proxy.offer(uplink())
        await broker.incoming.put(
            SimpleNamespace(
                topic="fictional/root/2/e/Fictional/" + RADIO, payload=envelope(), retain=False
            )
        )
        await eventually(lambda: task.done())
        assert len(writer.frames) == len(broker.published) == 1
        assert broker.closed and not proxy.connected
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_separate_session_publishes_only_firmware_envelopes_and_writes_owned_radio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(
        _separate_session_publishes_only_firmware_envelopes_and_writes_owned_radio(monkeypatch)
    )


async def _proxy_queue_is_bounded_and_invalid_frames_do_not_publish() -> None:
    proxy = FirmwareProxy(POLICY, lambda: True, lambda _packet, _origin, _target: None)
    proxy.connected = True
    proxy.offer(uplink(envelope(decoded=True)))
    for _ in range(100):
        proxy.offer(uplink())
    assert proxy.dropped == 37
    assert proxy.code == "proxy_queue_full"


def test_proxy_queue_is_bounded_and_invalid_frames_do_not_publish() -> None:
    asyncio.run(_proxy_queue_is_bounded_and_invalid_frames_do_not_publish())


def test_paused_forwarding_keeps_the_session_and_bounds_and_reports_its_buffers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        broker, writer = FakeBroker(), PhysicalWriter()
        forwarding = False
        acks: list[int] = []

        def client(**kwargs: Any) -> FakeBroker:
            broker.arguments = kwargs
            return broker

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        proxy = FirmwareProxy(
            POLICY,
            lambda: True,
            lambda packet, _origin, _target: acks.append(packet),
            forwarding=lambda: forwarding,
        )
        downlink = SimpleNamespace(
            topic="fictional/root/2/e/Fictional/" + RADIO, payload=envelope(), retain=False
        )
        task = asyncio.create_task(proxy.run(writer))
        try:
            await eventually(lambda: proxy.connected)
            proxy.offer(uplink())
            await broker.incoming.put(downlink)
            # The publisher now holds the first message, and the queue holds the next 64.
            await asyncio.sleep(0.1)
            for _ in range(70):
                proxy.offer(uplink())
            assert proxy.dropped == 6 and proxy.code == "proxy_queue_full"
            incoming = broker.arguments["queue_type"](
                broker.arguments["max_queued_incoming_messages"]
            )
            for _ in range(65):
                incoming.put_nowait(downlink)
            assert incoming.qsize() == 64 and proxy.dropped == 7
            assert broker.published == [] and writer.frames == [] and acks == []
            assert proxy.connected and not broker.closed and not task.done()
            forwarding = True
            await eventually(lambda: len(acks) == 65 and len(writer.frames) == 1)
            assert len(broker.published) == 65
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())


def proxy_settings() -> DirectSettings:
    return DirectSettings(
        "Fixture",
        "network-a",
        "tcp",
        "radio.invalid",
        RADIO,
        mqtt_proxy_enabled=True,
        mqtt_proxy_broker="broker.invalid:8883",
    )


def test_a_probe_keeps_the_broker_session_and_a_changed_policy_replaces_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        brokers: list[FakeBroker] = []

        def client(**_kwargs: Any) -> FakeBroker:
            brokers.append(FakeBroker())
            return brokers[-1]

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        session, writer, stop = configured_session(), PhysicalWriter(), asyncio.Event()
        acks: list[int] = []
        proxy = RadioMqttProxy(
            proxy_settings(),
            session,
            lambda: True,
            lambda packet, _origin, _target: acks.append(packet),
        )
        topic, payload = "fictional/root/2/e/LongMod/" + RADIO, envelope(channel="LongMod")
        downlink = SimpleNamespace(topic=topic, payload=payload, retain=False)
        task = asyncio.create_task(proxy.run(writer, stop))
        try:
            await eventually(lambda: proxy.connected)
            session.probe()
            proxy.offer(uplink(payload, topic=topic))
            await brokers[0].incoming.put(downlink)
            await asyncio.sleep(0.3)
            assert proxy.state == "connected" and not proxy.connected
            assert brokers[0].published == [] and writer.frames == []
            configure(session, 43)
            await eventually(lambda: acks == [42] and len(writer.frames) == 1)
            assert len(brokers) == 1 and not brokers[0].closed

            session.probe()
            proxy.offer(uplink(payload, topic=topic))
            await brokers[0].incoming.put(downlink)
            configure(session, 44, root="fictional/changed")
            # Nothing more passes, even before the owner has closed the former session.
            assert not proxy.connected
            await eventually(lambda: len(brokers) == 2 and proxy.connected)
            assert brokers[0].closed and brokers[1].subscribed
            assert all(value.startswith("fictional/changed/") for value in brokers[1].subscribed)
            assert acks == [42] and len(writer.frames) == len(brokers[0].published) == 1
            assert brokers[1].published == []

            session.ready = False
            await eventually(lambda: brokers[1].closed)
            assert len(brokers) == 2 and not proxy.connected
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(check())


def test_only_a_failed_broker_session_waits_before_the_next_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        attempts: list[float] = []

        def client(**_kwargs: Any) -> FakeBroker:
            attempts.append(asyncio.get_running_loop().time())
            raise OSError("Synthetic broker outage")

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        monkeypatch.setattr(radio_mqtt_proxy, "RETRY_SECONDS", 0.6)
        session, stop = configured_session(), asyncio.Event()
        proxy = RadioMqttProxy(
            proxy_settings(), session, lambda: True, lambda _packet, _origin, _target: None
        )
        task = asyncio.create_task(proxy.run(PhysicalWriter(), stop))
        try:
            await eventually(lambda: len(attempts) == 2)
            assert attempts[1] - attempts[0] >= 0.6
            await eventually(lambda: proxy.code == "proxy_connection_unavailable")
            assert not proxy.connected
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(check())


def test_late_broker_ack_after_ownership_loss_is_not_recorded_or_replayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        class SlowBroker(FakeBroker):
            async def publish(
                self, topic: str, payload: bytes, *, qos: int, retain: bool, timeout: float
            ) -> None:
                entered.set()
                await release.wait()
                await super().publish(topic, payload, qos=qos, retain=retain, timeout=timeout)

        broker, writer = SlowBroker(), PhysicalWriter()
        owned = True
        acks: list[int] = []

        def client(**_kwargs: Any) -> SlowBroker:
            return broker

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        proxy = FirmwareProxy(
            POLICY, lambda: owned, lambda packet, _origin, _target: acks.append(packet)
        )
        task = asyncio.create_task(proxy.run(writer))
        try:
            await eventually(lambda: proxy.connected)
            proxy.offer(uplink())
            proxy.offer(uplink())
            await asyncio.wait_for(entered.wait(), 2)
            owned = False
            release.set()
            await asyncio.wait_for(task, 2)
            assert acks == [] and len(broker.published) == 1 and writer.frames == []
            assert not proxy.connected
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())
