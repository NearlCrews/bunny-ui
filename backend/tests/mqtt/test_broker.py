"""Actual owned Mosquitto ACL, QoS, retained, reconnect, and verified TLS acceptance."""

import asyncio
import json
import logging
import os
import re
import ssl
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

import aiomqtt
import pytest
from bunnyui.domain.ingestion import BrokerMessage
from bunnyui.domain.sources import MqttSettings
from bunnyui_meshtastic_mqtt import decode
from bunnyui_meshtastic_mqtt.generated.meshtastic import mesh_pb2, mqtt_pb2, portnums_pb2
from bunnyui_meshtastic_mqtt.transport import (
    BrokerConnection,
    SubscriptionError,
    SubscriptionStatus,
    receive,
)

from deploy.fixture import HarnessError
from deploy.mqtt_fixture import BrokerFixture, load

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class BrokerSpec:
    fixture: BrokerFixture
    port: int
    tls_port: int
    ca_file: Path

    def password(self, role: Literal["subscriber", "publisher"]) -> str:
        path = self.fixture.directory / f"{role}.password"
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise HarnessError("Owned broker secret must be a private regular file")
        return path.read_text().strip()

    def client(
        self,
        *,
        role: Literal["subscriber", "publisher"] = "publisher",
        identifier: str = "fixture-publisher",
        tls: bool = False,
        protocol: aiomqtt.ProtocolVersion = aiomqtt.ProtocolVersion.V311,
    ) -> aiomqtt.Client:
        logger = logging.Logger("bunnyui.fixture.mqtt")
        logger.disabled, logger.propagate = True, False
        return aiomqtt.Client(
            "127.0.0.1",
            self.tls_port if tls else self.port,
            username=role,
            password=self.password(role),
            identifier=identifier,
            protocol=protocol,
            will=None,
            timeout=3,
            logger=logger,
            tls_context=ssl.create_default_context(cafile=str(self.ca_file)) if tls else None,
            tls_insecure=False if tls else None,
        )

    def connection(self, topic: str, identifier: str, *, tls: bool = False) -> BrokerConnection:
        return BrokerConnection(
            MqttSettings(
                "Owned MQTT Fixture",
                "fictional-network",
                "127.0.0.1",
                (topic,),
                self.tls_port if tls else self.port,
                tls=tls,
                allow_insecure=not tls,
            ),
            identifier,
            "subscriber",
            self.password("subscriber"),
        )


@pytest.fixture
def broker_spec() -> BrokerSpec:
    configured = os.environ.get("BUNNY_UI_TEST_MQTT_CONFIG")
    if configured is None:
        pytest.skip("owned loopback MQTT fixture configuration was not provided")
    path = Path(configured)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        pytest.fail("MQTT configuration must be a private owned fixture file")
    fixture = load(path)
    if path.resolve() != fixture.connection_file:
        pytest.fail("MQTT configuration must be this fixture's connection metadata")
    metadata = json.loads(path.read_text())
    if (
        metadata.get("fixture_only") is not True
        or metadata.get("host") != "127.0.0.1"
        or metadata.get("project") != fixture.project
    ):
        pytest.fail("real broker tests require the explicitly owned loopback fixture")
    for name in ("subscriber_password_file", "publisher_password_file", "ca_file"):
        candidate = Path(metadata[name])
        if candidate.parent != fixture.directory or candidate.is_symlink():
            pytest.fail("MQTT fixture secret path escaped its private directory")
    return BrokerSpec(fixture, metadata["port"], metadata["tls_port"], Path(metadata["ca_file"]))


class Subscription:
    def __init__(self, connection: BrokerConnection) -> None:
        self.connection = connection
        self.messages: asyncio.Queue[BrokerMessage] = asyncio.Queue()
        self.statuses: list[SubscriptionStatus] = []
        self.subscribed = asyncio.Event()
        self.stop = asyncio.Event()
        self.running: asyncio.Task[None] | None = None

    async def on_message(self, message: BrokerMessage) -> None:
        await self.messages.put(message)

    async def on_status(self, status: SubscriptionStatus) -> None:
        self.statuses.append(status)
        if status.state == "subscribed":
            self.subscribed.set()

    async def start(self) -> None:
        self.running = asyncio.create_task(
            receive(self.connection, self.on_message, self.on_status, self.stop)
        )
        ready = asyncio.create_task(self.subscribed.wait())
        try:
            done, _ = await asyncio.wait(
                (ready, self.running), timeout=8, return_when=asyncio.FIRST_COMPLETED
            )
            if self.running in done:
                await self.running
            if ready not in done:
                raise AssertionError("Owned MQTT subscription did not become ready")
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)

    async def close(self) -> None:
        self.stop.set()
        if self.running is not None:
            await asyncio.wait_for(self.running, 10)


def _wire(packet_id: int) -> bytes:
    user = mesh_pb2.User(id="!12345678", long_name="Synthetic Broker Node", short_name="TEST")
    packet = mesh_pb2.MeshPacket(id=packet_id, to=0xFFFFFFFF, hop_start=3, hop_limit=3)
    setattr(packet, "from", 0x12345678)
    packet.decoded.portnum = portnums_pb2.NODEINFO_APP
    packet.decoded.payload = user.SerializeToString()
    return mqtt_pb2.ServiceEnvelope(
        packet=packet, channel_id="Synthetic", gateway_id="!aabbccdd"
    ).SerializeToString()


def _scope(spec: BrokerSpec, label: str) -> tuple[str, str]:
    root = f"{spec.fixture.prefix}/{label}-{uuid4().hex[:8]}/2/e"
    return root + "/#", root + "/Synthetic/!aabbccdd"


def test_actual_transport_qos1_retained_malformed_then_valid_and_no_will(
    broker_spec: BrokerSpec,
) -> None:
    async def check() -> None:
        subscription, topic = _scope(broker_spec, "qos")
        client_id = "hop-observer-" + uuid4().hex[:8]
        session = Subscription(broker_spec.connection(subscription, client_id))
        async with broker_spec.client(identifier="fixture-qos-publisher") as publisher:
            await publisher.publish(topic, _wire(1), qos=1, retain=True)
            try:
                await session.start()
                retained = await asyncio.wait_for(session.messages.get(), 3)
                assert retained.retained
                result = decode(retained)
                assert (
                    result.observation is not None and result.observation.ingest_class == "retained"
                )
                await publisher.publish(topic, b"\xff", qos=1)
                await publisher.publish(topic, _wire(2), qos=1)
                malformed = await asyncio.wait_for(session.messages.get(), 3)
                valid = await asyncio.wait_for(session.messages.get(), 3)
                assert decode(malformed).observation is None
                result = decode(valid)
                assert result.observation is not None and result.observation.packet_id == 2
                assert result.observation.ingest_class == "live" and not valid.retained
            finally:
                await session.close()
                await publisher.publish(topic, b"", qos=1, retain=True)
        logs = broker_spec.fixture.logs()
        assert re.search(rf"Sending PUBLISH to {client_id} .*q1", logs)
        assert f"Received PUBLISH from {client_id}" not in logs
        start = logs.index("as " + client_id)
        assert "No will message specified." in logs[start : start + 700]
        assert session.statuses[-1].state == "stopped"

    asyncio.run(check())


def test_actual_subscriber_credentials_cannot_publish(broker_spec: BrokerSpec) -> None:
    async def check() -> None:
        subscription, topic = _scope(broker_spec, "acl")
        observer = Subscription(broker_spec.connection(subscription, "hop-acl-observer"))
        attacker = "fixture-denied-" + uuid4().hex[:8]
        try:
            await observer.start()
            async with broker_spec.client(
                role="subscriber", identifier=attacker, protocol=aiomqtt.ProtocolVersion.V5
            ) as client:
                with suppress(aiomqtt.MqttError):
                    await client.publish(topic, _wire(3), qos=1)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(observer.messages.get(), 0.25)
            logs = broker_spec.fixture.logs()
            assert f"Denied PUBLISH from {attacker}" in logs
        finally:
            await observer.close()

    asyncio.run(check())


def test_actual_subscriber_cannot_read_outside_its_prefix(broker_spec: BrokerSpec) -> None:
    async def check() -> None:
        topic = f"synthetic-outside/{broker_spec.fixture.project}/denied"
        async with broker_spec.client(
            role="subscriber", identifier="fixture-outside-observer"
        ) as observer:
            await observer.subscribe(topic, qos=1)
            async with broker_spec.client(identifier="fixture-outside-publisher") as publisher:
                await publisher.publish(topic, _wire(6), qos=1)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(anext(observer.messages), 0.25)
        logs = broker_spec.fixture.logs()
        assert "Received PUBLISH from fixture-outside-publisher" in logs
        assert "Denied PUBLISH from fixture-outside-publisher" not in logs

    asyncio.run(check())


def test_actual_password_authentication_required(broker_spec: BrokerSpec) -> None:
    async def check() -> None:
        with pytest.raises(aiomqtt.MqttError):
            async with aiomqtt.Client(
                "127.0.0.1",
                broker_spec.port,
                username="subscriber",
                password="fictional-wrong-password",
                timeout=3,
            ):
                raise AssertionError("An incorrect password was accepted")

    asyncio.run(check())


def test_actual_verified_tls_chain_receives_data(
    broker_spec: BrokerSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(broker_spec.ca_file))

    async def check() -> None:
        subscription, topic = _scope(broker_spec, "tls")
        session = Subscription(broker_spec.connection(subscription, "hop-tls-observer", tls=True))
        try:
            await session.start()
            async with broker_spec.client(
                identifier="fixture-tls-publisher", tls=True
            ) as publisher:
                await publisher.publish(topic, _wire(4), qos=1)
            message = await asyncio.wait_for(session.messages.get(), 3)
            result = decode(message)
            assert result.observation is not None and result.observation.packet_id == 4
        finally:
            await session.close()

    asyncio.run(check())


def test_actual_untrusted_tls_certificate_is_rejected(
    broker_spec: BrokerSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)

    async def check() -> None:
        subscription, _ = _scope(broker_spec, "untrusted")
        session = Subscription(
            broker_spec.connection(subscription, "hop-untrusted-observer", tls=True)
        )
        with pytest.raises(SubscriptionError) as failure:
            await session.start()
        assert failure.value.code == "connection_failed"
        assert session.statuses[-1].state == "failed"
        assert session.messages.empty()

    asyncio.run(check())


def test_actual_disconnect_requires_a_new_receive_call(broker_spec: BrokerSpec) -> None:
    async def check() -> None:
        subscription, topic = _scope(broker_spec, "reconnect")
        first = Subscription(broker_spec.connection(subscription, "hop-reconnect-first"))
        second: Subscription | None = None
        try:
            await first.start()
            await asyncio.to_thread(broker_spec.fixture.restart)
            assert first.running is not None
            with pytest.raises(SubscriptionError) as failure:
                await asyncio.wait_for(first.running, 8)
            assert failure.value.code == "disconnected"
            assert first.statuses[-1].state == "disconnected"
            metadata = json.loads(broker_spec.fixture.connection_file.read_text())
            restarted = BrokerSpec(
                broker_spec.fixture, metadata["port"], metadata["tls_port"], broker_spec.ca_file
            )
            second = Subscription(restarted.connection(subscription, "hop-reconnect-second"))
            await second.start()
            async with restarted.client(identifier="fixture-reconnect-publisher") as publisher:
                await publisher.publish(topic, _wire(5), qos=1)
            message = await asyncio.wait_for(second.messages.get(), 3)
            assert decode(message).observation is not None
        finally:
            if first.running is not None:
                first.stop.set()
                await asyncio.gather(first.running, return_exceptions=True)
            if second is not None:
                await second.close()

    asyncio.run(check())


def test_fixture_metadata_and_secret_files_stay_private(broker_spec: BrokerSpec) -> None:
    fixture = broker_spec.fixture
    assert fixture.directory.stat().st_mode & 0o077 == 0
    for path in (
        fixture.connection_file,
        broker_spec.ca_file,
        fixture.directory / "subscriber.password",
        fixture.directory / "publisher.password",
        fixture.directory / "server.key",
    ):
        assert path.stat().st_mode & 0o077 == 0
    assert broker_spec.port > 1023 and broker_spec.tls_port > 1023
    assert broker_spec.port != broker_spec.tls_port
