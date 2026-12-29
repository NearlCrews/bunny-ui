"""Exercise the firmware conduit against a separate owned, authenticated broker."""

import asyncio
import json
import logging
import os
import ssl
from collections.abc import Callable
from pathlib import Path

import aiomqtt
import pytest
from bunnyui.domain.mqtt_proxy import FirmwareMqtt
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, mqtt_pb2
from bunnyui_meshtastic_mqtt.proxy import FirmwareProxy, ProxyPolicy

from deploy.mqtt_fixture import initialize, load

pytestmark = pytest.mark.integration
RADIO = "!12345678"
REMOTE = "!87654321"


def envelope(packet_id: int, gateway: str, *, recipient: str = RADIO) -> bytes:
    packet = mesh_pb2.MeshPacket(id=packet_id, to=int(recipient[1:], 16), encrypted=b"fixture")
    setattr(packet, "from", int(gateway[1:], 16))
    return mqtt_pb2.ServiceEnvelope(
        packet=packet, channel_id="Fixture", gateway_id=gateway
    ).SerializeToString()


class Writer:
    def __init__(self) -> None:
        self.values: asyncio.Queue[bytes] = asyncio.Queue()

    async def write(self, payload: bytes) -> None:
        self.values.put_nowait(payload)


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def test_actual_tls_proxy_preserves_bytes_refuses_retained_and_fences_lost_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = os.environ.get("BUNNY_UI_TEST_MQTT_CONFIG")
    if configured is None:
        pytest.skip("owned loopback MQTT fixture configuration was not provided")
    load(Path(configured))
    fixture = initialize()
    try:
        # This dedicated account needs both directions; the shared observer stays read-only.
        with (fixture.directory / "acl").open("a") as stream:
            stream.write(f"topic read {fixture.prefix}/#\n")
        fixture.up()
        metadata = json.loads(fixture.connection_file.read_text())
        monkeypatch.setenv("SSL_CERT_FILE", str(fixture.directory / "ca.pem"))

        async def check() -> None:
            authority = f"127.0.0.1:{metadata['tls_port']}"
            firmware = FirmwareMqtt(
                True,
                True,
                True,
                True,
                authority,
                fixture.prefix,
                "publisher",
                (fixture.directory / "publisher.password").read_text().strip(),
            )
            policy = ProxyPolicy(
                RADIO, firmware, authority, frozenset({"Fixture"}), frozenset({"Fixture"})
            )
            owned = True
            accepted: list[tuple[int, int, int]] = []

            def acknowledge(packet_id: int, sender: int, recipient: int) -> None:
                accepted.append((packet_id, sender, recipient))

            proxy = FirmwareProxy(policy, lambda: owned, acknowledge)
            writer = Writer()
            logger = logging.Logger("bunnyui.fixture.proxy")
            logger.disabled, logger.propagate = True, False
            topic = fixture.prefix + "/2/e/Fixture/"
            running: asyncio.Task[None] | None = None
            try:
                async with aiomqtt.Client(
                    hostname="127.0.0.1",
                    port=metadata["tls_port"],
                    username="publisher",
                    password=firmware.password,
                    identifier="fixture-proxy-peer",
                    protocol=aiomqtt.ProtocolVersion.V311,
                    tls_context=ssl.create_default_context(),
                    timeout=5,
                    logger=logger,
                ) as peer:
                    retained = envelope(70, REMOTE)
                    await peer.publish(topic + REMOTE, retained, qos=1, retain=True)
                    running = asyncio.create_task(proxy.run(writer))
                    await wait_until(lambda: proxy.connected)
                    await wait_until(lambda: proxy.dropped == 1)
                    assert proxy.code == "proxy_retained_refused"
                    assert writer.values.empty()
                    await peer.subscribe(topic + RADIO, qos=1)

                    original = envelope(42, RADIO, recipient=REMOTE)
                    proxy.offer(
                        mesh_pb2.FromRadio(
                            mqttClientProxyMessage=mesh_pb2.MqttClientProxyMessage(
                                topic=topic + RADIO, data=original
                            )
                        ).SerializeToString()
                    )
                    observed = await asyncio.wait_for(anext(peer.messages), 5)
                    assert bytes(observed.payload) == original
                    await wait_until(lambda: bool(accepted))
                    assert accepted == [(42, int(RADIO[1:], 16), int(REMOTE[1:], 16))]
                    echoed = mesh_pb2.ToRadio.FromString(
                        await asyncio.wait_for(writer.values.get(), 5)
                    )
                    assert echoed.mqttClientProxyMessage.data == original

                    response = envelope(43, REMOTE)
                    await peer.publish(topic + REMOTE, response, qos=1)
                    forwarded = mesh_pb2.ToRadio.FromString(
                        await asyncio.wait_for(writer.values.get(), 5)
                    )
                    assert forwarded.mqttClientProxyMessage.topic == topic + REMOTE
                    assert forwarded.mqttClientProxyMessage.data == response

                    owned = False
                    await peer.publish(topic + REMOTE, envelope(44, REMOTE), qos=1)
                    await asyncio.wait_for(running, 5)
                    assert writer.values.empty()
                    assert len(accepted) == 1
                    assert not proxy.connected
            finally:
                if running is not None:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)

        asyncio.run(check())
    finally:
        try:
            fixture.logs()
        finally:
            fixture.down()
