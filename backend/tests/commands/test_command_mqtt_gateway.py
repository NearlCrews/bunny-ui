"""An MQTT-only diagnostic travels through the existing physical radio connection."""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bunnyui.domain.command_routing import CommandError, Operation
from bunnyui.domain.commands import CommandState
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import NodeNotFound, utc_now
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime import direct_source
from bunnyui.services.commands import CommandService
from bunnyui.services.sources import SourceService
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.projector import Projector
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic.generated.meshtastic import (
    mesh_pb2,
    module_config_pb2,
    mqtt_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic_mqtt import proxy as proxy_module

from backend.tests.commands.test_command_gateway import CommandGateway, prepared, submit
from backend.tests.direct.fake_gateway import LOCAL, PEER
from backend.tests.direct.test_runtime import (
    SOURCE,
    SupervisorClock,
    collector,
    eventually,
    running,
    seed,
)
from backend.tests.mqtt.test_firmware_proxy import FakeBroker

pytestmark = pytest.mark.integration


class MqttCommandGateway(CommandGateway):
    def __init__(self) -> None:
        super().__init__()
        self.live_once = False
        self.proxy_received: list[mesh_pb2.MqttClientProxyMessage] = []
        self.mqtt_encryption = True
        self.mqtt_root = "fictional/root"

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        frames = super()._handshake(nonce)
        frames[4:4] = [
            mesh_pb2.FromRadio(
                moduleConfig=module_config_pb2.ModuleConfig(
                    mqtt=module_config_pb2.ModuleConfig.MQTTConfig(
                        enabled=True,
                        encryption_enabled=self.mqtt_encryption,
                        proxy_to_client_enabled=True,
                        tls_enabled=True,
                        address="broker.invalid:8883",
                        root=self.mqtt_root,
                        username="fixture-user",
                        password="fixture-password",
                    )
                )
            )
        ]
        for value in frames:
            if value.WhichOneof("payload_variant") == "channel":
                value.channel.settings.uplink_enabled = True
                value.channel.settings.downlink_enabled = True
            if value.WhichOneof("payload_variant") == "node_info" and value.node_info.num == PEER:
                value.node_info.via_mqtt = True
        return frames

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        self.commands.append(packet)
        encrypted = mesh_pb2.MeshPacket(
            id=packet.id, to=packet.to, encrypted=b"fixture-outgoing-ciphertext"
        )
        setattr(encrypted, "from", LOCAL)
        envelope = mqtt_pb2.ServiceEnvelope(
            packet=encrypted, channel_id="Fictional", gateway_id=f"!{LOCAL:08x}"
        )
        await self.reply(
            writer,
            [
                mesh_pb2.FromRadio(
                    mqttClientProxyMessage=mesh_pb2.MqttClientProxyMessage(
                        topic=f"fictional/root/2/e/Fictional/!{LOCAL:08x}",
                        data=envelope.SerializeToString(),
                    )
                )
            ],
        )

    async def on_proxy(
        self, writer: asyncio.StreamWriter, message: mesh_pb2.MqttClientProxyMessage
    ) -> None:
        self.proxy_received.append(message)
        envelope = mqtt_pb2.ServiceEnvelope.FromString(message.data)
        if getattr(envelope.packet, "from") == LOCAL:
            ack = mesh_pb2.MeshPacket(
                id=9876,
                to=LOCAL,
                via_mqtt=True,
                transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_MQTT,
            )
            setattr(ack, "from", LOCAL)
            ack.decoded.portnum = portnums_pb2.ROUTING_APP
            ack.decoded.request_id = envelope.packet.id
            ack.decoded.payload = mesh_pb2.Routing(
                error_reason=mesh_pb2.Routing.NONE
            ).SerializeToString()
            await self.reply(writer, [mesh_pb2.FromRadio(packet=ack)])
        else:
            await self.reply(writer, [self.mqtt_answer()])

    def mqtt_answer(self) -> mesh_pb2.FromRadio:
        """The target's reply, as the radio reports it after it arrived through MQTT."""
        packet = mesh_pb2.MeshPacket(
            id=6543,
            to=LOCAL,
            via_mqtt=True,
            rx_time=int(utc_now().timestamp()) + 1,
            transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_MQTT,
        )
        setattr(packet, "from", PEER)
        packet.decoded.portnum = portnums_pb2.POSITION_APP
        packet.decoded.request_id = self.commands[0].id
        packet.decoded.payload = mesh_pb2.Position(
            latitude_i=420000000, longitude_i=-830000000
        ).SerializeToString()
        return mesh_pb2.FromRadio(packet=packet)


def remote_reply() -> SimpleNamespace:
    """The target's encrypted reply, as another gateway publishes it to the broker."""
    reply = mesh_pb2.MeshPacket(id=2345, to=LOCAL, encrypted=b"fixture-reply-ciphertext")
    setattr(reply, "from", PEER)
    remote = mqtt_pb2.ServiceEnvelope(packet=reply, channel_id="Fictional", gateway_id="!abcdef01")
    return SimpleNamespace(
        topic="fictional/root/2/e/Fictional/!abcdef01",
        payload=remote.SerializeToString(),
        retain=False,
    )


@pytest.mark.parametrize("scenario", ["broker_reply", "radio_reply", "changed_policy"])
def test_a_periodic_probe_overlaps_an_mqtt_only_command(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    async def check() -> None:
        brokers: list[FakeBroker] = []

        def client(**_kwargs: Any) -> FakeBroker:
            brokers.append(FakeBroker())
            return brokers[-1]

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        clock = SupervisorClock()
        monkeypatch.setattr(direct_source, "time", clock)
        async with MqttCommandGateway() as gateway:
            sources = seed(database, gateway.port)
            service = SourceService(PostgresSourceRepository(database), None)
            saved = service.direct_sources()[0]
            updated = service.save_direct_source(
                replace(
                    saved.settings,
                    mqtt_command_radio=True,
                    mqtt_proxy_enabled=True,
                    mqtt_proxy_broker="broker.invalid:8883",
                ),
                "fixture",
                "enable-mqtt",
                source_id=SOURCE,
                revision=saved.revision,
                allow_command_controls=True,
            )
            source = sources.start_generation(SOURCE, updated.revision)
            worker = collector(database, source, tmp_path / "mqtt-probe-spool")
            async with running(worker):
                command = submit(
                    await prepared(database, source), source, Operation.REQUEST_POSITION
                )
                repository = PostgresCommandRepository(database)

                def state() -> CommandState:
                    return repository.get(command.request.id).state

                await eventually(lambda: state() is CommandState.BROKER_ACCEPTED)
                gateway.hold_probe = True
                if scenario == "changed_policy":
                    gateway.mqtt_root = "fictional/changed"
                # Reach the production probe interval without waiting for it.
                clock.advance(direct_source.PROBE_INTERVAL_SECONDS + 1)
                await eventually(lambda: worker.health.probe_active)
                if scenario == "radio_reply":
                    await gateway.send(gateway.mqtt_answer())
                else:
                    await brokers[0].incoming.put(remote_reply())
                await asyncio.sleep(0.5)
                assert len(brokers) == 1 and not brokers[0].closed
                assert gateway.proxy_received == [] and state() is CommandState.BROKER_ACCEPTED
                gateway.release.set()
                await eventually(lambda: not worker.health.probe_active)
                if scenario == "changed_policy":
                    await eventually(lambda: len(brokers) == 2 and bool(brokers[1].subscribed))
                    await asyncio.sleep(0.5)
                    # The former session closed together with the reply that it still held.
                    assert brokers[0].closed and gateway.proxy_received == []
                    assert state() is CommandState.BROKER_ACCEPTED
                    assert brokers[1].published == []
                else:
                    await eventually(lambda: state() is CommandState.COMPLETED)
                    evidence = repository.get(command.request.id).evidence
                    assert evidence[-1].via_mqtt and evidence[-1].origin_id == f"!{PEER:08x}"
                    assert len(brokers) == 1 and not brokers[0].closed
                assert len(brokers[0].published) == 1
                assert len(gateway.commands) == gateway.connections == 1

    asyncio.run(check())


def test_mqtt_only_command_uses_radio_proxy_and_broker_echo_never_completes(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        broker = FakeBroker()

        def client(**_kwargs: Any) -> FakeBroker:
            return broker

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", client)
        async with MqttCommandGateway() as gateway:
            sources = seed(database, gateway.port)
            service = SourceService(PostgresSourceRepository(database), None)
            saved = service.direct_sources()[0]
            assert isinstance(saved.settings, DirectSettings)
            updated = service.save_direct_source(
                replace(
                    saved.settings,
                    mqtt_command_radio=True,
                    mqtt_proxy_enabled=True,
                    mqtt_proxy_broker="broker.invalid:8883",
                ),
                "fixture",
                "enable-mqtt",
                source_id=SOURCE,
                revision=saved.revision,
                allow_command_controls=True,
            )
            source = sources.start_generation(SOURCE, updated.revision)
            worker = collector(database, source, tmp_path / "mqtt-spool")
            async with running(worker):
                command_service = await prepared(database, source)
                command = submit(command_service, source, Operation.REQUEST_POSITION)
                repository = PostgresCommandRepository(database)
                await eventually(
                    lambda: repository.get(command.request.id).state is CommandState.BROKER_ACCEPTED
                )
                assert len(gateway.commands) == gateway.connections == 1
                assert command.request.target.mqtt_only and command.request.radio.selected_for_mqtt
                topic, payload, _qos, _retained = broker.published[0]
                await broker.incoming.put(
                    SimpleNamespace(topic=topic, payload=payload, retain=False)
                )
                await eventually(lambda: len(gateway.proxy_received) == 1)
                await asyncio.sleep(0.2)
                assert repository.get(command.request.id).state is CommandState.BROKER_ACCEPTED
                await broker.incoming.put(remote_reply())
                await eventually(
                    lambda: repository.get(command.request.id).state is CommandState.COMPLETED
                )
                result = repository.get(command.request.id)
                assert result.evidence[-1].via_mqtt
                assert result.evidence[-1].origin_id == f"!{PEER:08x}"
                assert len(gateway.commands) == gateway.connections == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    "selected,proxy_enabled,encryption,reason",
    [
        (False, False, True, "no_command_radio_selected"),
        (True, False, True, "mqtt_proxy_unavailable"),
        (True, True, False, "mqtt_encryption_required"),
    ],
)
def test_missing_mqtt_prerequisite_never_opens_broker_or_writes_command(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selected: bool,
    proxy_enabled: bool,
    encryption: bool,
    reason: str,
) -> None:
    async def check() -> None:
        def unexpected_client(**_kwargs: Any) -> FakeBroker:
            raise AssertionError("A refused MQTT configuration must never open a broker session")

        monkeypatch.setattr(proxy_module.aiomqtt, "Client", unexpected_client)
        async with MqttCommandGateway() as gateway:
            gateway.mqtt_encryption = encryption
            sources = seed(database, gateway.port)
            service = SourceService(PostgresSourceRepository(database), None)
            saved = service.direct_sources()[0]
            updated = service.save_direct_source(
                replace(
                    saved.settings,
                    mqtt_command_radio=selected,
                    mqtt_proxy_enabled=proxy_enabled,
                    mqtt_proxy_broker="broker.invalid:8883" if proxy_enabled else "",
                ),
                "fixture",
                "configure-refused-mqtt",
                source_id=SOURCE,
                revision=saved.revision,
                allow_command_controls=True,
            )
            source = sources.start_generation(SOURCE, updated.revision)
            worker = collector(database, source, tmp_path / "refused-mqtt-spool")
            async with running(worker):
                await eventually(lambda: worker.health.radio_verified_at is not None)
                await worker.report()
                routes = PostgresCommandRoutes(database)
                target = mesh_node_id(source.settings.network_id, PEER)
                with Projector(database) as projector:

                    def projected() -> bool:
                        projector.run_once()
                        try:
                            return routes.capabilities(target).reason == reason
                        except NodeNotFound:
                            return False

                    await eventually(projected)
                    while projector.run_once():
                        pass
                profile = routes.capabilities(target)
                assert profile.mqtt_only and profile.reason == reason
                assert profile.sources and not profile.sources[0].ready
                repository = PostgresCommandRepository(database)
                with pytest.raises(CommandError, match=reason):
                    submit(CommandService(repository, routes), source, Operation.REQUEST_POSITION)
                assert gateway.commands == [] and gateway.proxy_received == []

    asyncio.run(check())
