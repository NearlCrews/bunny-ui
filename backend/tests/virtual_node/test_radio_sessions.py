"""Apps, the session service, the shared queue, and one fake radio, with real storage."""

import asyncio
import base64
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from typing import Self

import pytest
from bunnyui.domain.commands import Command, CommandState
from bunnyui.domain.observations import utc_now
from bunnyui.domain.owner_management import OwnerJob, OwnerProfile, OwnerQualification, TestedRadios
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.virtual_nodes import VirtualNode, VirtualNodeSettings
from bunnyui.runtime import direct_source, virtual_node_link, virtual_node_source
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_supervisor import SourceSupervisor
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.runtime.virtual_node_link import LinkMessage, encode, socket_path
from bunnyui.runtime.virtual_node_process import VirtualNodeKeeper, serve
from bunnyui.runtime.virtual_node_server import VirtualNodeServer
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.services.owner_management import OwnerService
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.message_tables import ConversationRow, MessageRow
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceHealthRow
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    module_config_pb2,
    portnums_pb2,
)
from sqlalchemy import select, text

from backend.tests.commands.test_command_gateway import prepared
from backend.tests.direct.fake_gateway import LOCAL, PEER, FakeGateway
from backend.tests.direct.test_owner_integration import enroll, post, receipt
from backend.tests.direct.test_runtime import (
    OBSERVATION_KEY,
    SOURCE,
    observation_key_file,
    seed,
)
from backend.tests.history_api.support import open_harness

from .app_client import App, eventually
from .test_session_service import free_port

pytestmark = pytest.mark.integration
ERROR = mesh_pb2.Routing
WIFI = "fictional-wifi-password"
WORDS = "Fictional words from an app"
PRIVATE_KEY = b"fictional-private-key-32-bytes.."
MQTT_PASSWORD = "fictional-mqtt-password"
BLUETOOTH_PIN = 271828


class AppRadio(FakeGateway):
    """A radio that takes messages and settings, and answers like the pinned firmware."""

    def __init__(self) -> None:
        super().__init__(live_once=False)
        self.packets: list[mesh_pb2.MeshPacket] = []
        self.wifi = WIFI
        self.answering = True
        # The time until a changed setting shows in the radio's own answers.
        self.apply_seconds = 0.0

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        values = super()._handshake(nonce)
        network = config_pb2.Config.NetworkConfig(
            wifi_enabled=True, wifi_ssid="fictional", wifi_psk=self.wifi
        )
        lora = config_pb2.Config.LoRaConfig(hop_limit=3, tx_enabled=True)
        security = config_pb2.Config.SecurityConfig(private_key=PRIVATE_KEY)
        bluetooth = config_pb2.Config.BluetoothConfig(fixed_pin=BLUETOOTH_PIN)
        mqtt = module_config_pb2.ModuleConfig.MQTTConfig(password=MQTT_PASSWORD)
        values[4:4] = [
            mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)),
            mesh_pb2.FromRadio(config=config_pb2.Config(network=network)),
            mesh_pb2.FromRadio(config=config_pb2.Config(security=security)),
            mesh_pb2.FromRadio(config=config_pb2.Config(bluetooth=bluetooth)),
            mesh_pb2.FromRadio(moduleConfig=module_config_pb2.ModuleConfig(mqtt=mqtt)),
            mesh_pb2.FromRadio(channel={"index": 0, "role": 1, "settings": {"name": "Fictional"}}),
        ]
        return values

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        self.packets.append(packet)
        status = mesh_pb2.QueueStatus(free=15, maxlen=16, mesh_packet_id=packet.id)
        messages = [mesh_pb2.FromRadio(queueStatus=status)]
        own = packet.to in {LOCAL, 0xFFFFFFFF}
        if packet.decoded.portnum == portnums_pb2.ADMIN_APP:
            change = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
            if change.set_config.HasField("network"):
                password = change.set_config.network.wifi_psk
                asyncio.get_running_loop().call_later(
                    self.apply_seconds, setattr, self, "wifi", password
                )
        if self.answering or own:
            answer = self.live_packet(
                portnums_pb2.ROUTING_APP,
                mesh_pb2.Routing(error_reason=ERROR.NONE).SerializeToString(),
                (packet.id + 1) & 0xFFFFFFFF or 1,
            )
            setattr(answer.packet, "from", LOCAL if own else PEER)
            answer.packet.to, answer.packet.decoded.request_id = LOCAL, packet.id
            messages.append(answer)
        await self.reply(writer, messages)

    async def say(self, body: str, packet_id: int) -> None:
        await self.send(self.live_packet(portnums_pb2.TEXT_MESSAGE_APP, body.encode(), packet_id))

    def sent_texts(self) -> list[str]:
        return [
            item.decoded.payload.decode()
            for item in self.packets
            if item.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
        ]


@dataclass
class Bench:
    database: Database
    directory: Path
    radio: AppRadio
    port: int
    node: VirtualNode
    nodes: PostgresVirtualNodeRepository
    owned: list[bool] = field(default_factory=lambda: [True])
    collection: asyncio.Task[None] | None = None

    @asynccontextmanager
    async def source(
        self, revision: int = 2, qualified: TestedRadios | None = None
    ) -> AsyncGenerator[DirectCollector]:
        if self.collection is not None:
            # A new generation starts only after the last report of the one before.
            await asyncio.wait_for(asyncio.shield(self.collection), 10)
        source = SourceRuntimeRepository(self.database).start_generation(SOURCE, revision)
        worker = DirectCollector(
            self.database,
            source,
            ObservationSpool(self.directory / "spool", epoch=source.epoch),
            lambda: self.owned[0],
            fingerprinter=HmacObservationFingerprinter(OBSERVATION_KEY, "fictional-v1"),
            runtime_dir=self.directory,
            tested_radios=qualified,
        )
        stop = asyncio.Event()
        task = self.collection = asyncio.create_task(worker.run(stop, lambda: None))
        try:
            await prepared(self.database, source)
            await eventually(lambda: worker.serves_apps)
            yield worker
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    def commands(self) -> list[Command]:
        return list(PostgresCommandRepository(self.database).page(limit=50).commands)

    def store_direct_text(self, keep: bool) -> None:
        messages = PostgresMessageRepository(self.database)
        (policy,) = messages.conversations("owner").policies
        if policy.store_direct != keep:
            messages.store_direct(policy.network_id, policy.revision, keep, "admin", "direct-text")

    def stored(self, without: str = "") -> str:
        """Everything that the database holds, so that a test can look for private words."""
        with self.database.session() as session:
            names = session.scalars(
                text("SELECT table_name FROM information_schema.tables "
                     "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'")
            ).all()  # fmt: skip
            return "\n".join(
                json.dumps(row, default=str, ensure_ascii=False)
                for name in names
                if name != without
                for row in session.scalars(text(f'SELECT to_jsonb(t) FROM "{name}" t'))
            )


@asynccontextmanager
async def bench(
    database: Database, radio_type: type[AppRadio] | None = None, **changes: object
) -> AsyncGenerator[Bench]:
    with TemporaryDirectory(prefix="bunny-") as name:
        directory = Path(name)
        async with (radio_type or AppRadio)() as radio:
            seed(database, radio.port)
            port = free_port()
            nodes = PostgresVirtualNodeRepository(database)
            settings = VirtualNodeSettings("Owned endpoint", SOURCE, port, enabled=True)
            node = nodes.create(replace(settings, **changes), "fixture", "create")  # type: ignore[arg-type]
            stop = asyncio.Event()
            server = VirtualNodeServer(socket_path(directory), away_seconds=0)
            service = asyncio.create_task(serve(server, nodes, stop, plan_seconds=0.1))
            try:
                await eventually(lambda: bool(server.statuses()))
                yield Bench(database, directory, radio, port, node, nodes)
            finally:
                stop.set()
                await asyncio.wait_for(service, 10)


@pytest.fixture
def linked(monkeypatch: pytest.MonkeyPatch) -> list[LinkMessage]:
    """Every message that crosses the link between the source and the session service."""
    messages: list[LinkMessage] = []

    def observed(message: LinkMessage) -> bytes:
        messages.append(message)
        return encode(message)

    monkeypatch.setattr(virtual_node_link, "encode", observed)
    return messages


def _link_bytes(messages: list[LinkMessage]) -> bytes:
    """Everything that crossed the link, also as the bytes inside its text encoding."""
    sent = b"\n".join(encode(item) for item in messages)
    return sent + b"\n".join(
        base64.b64decode(item) for item in re.findall(rb'"b64":"([^"]*)"', sent)
    )


@pytest.mark.parametrize("keep", [False, True])
def test_messages_travel_both_ways_and_their_text_rests_only_where_the_rule_allows(
    database: Database,
    linked: list[LinkMessage],
    caplog: pytest.LogCaptureFixture,
    keep: bool,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        async with bench(database) as b, b.source():
            b.store_direct_text(keep)
            async with App(b.port) as first, App(b.port) as second:
                await first.handshake()
                await second.handshake()
                assert {LOCAL, PEER} <= first.nodes()
                await first.text(WORDS, 4001, to=PEER)
                await eventually(lambda: first.results(4001) == [ERROR.NONE])
                assert first.queued(4001)
                await eventually(lambda: second.texts() == [WORDS])
                sent = b.radio.packets[0]
                assert (sent.id, sent.to, sent.hop_limit, sent.want_ack) == (4001, PEER, 3, True)
                assert b.radio.sent_texts() == [WORDS]
                await b.radio.say("An answer", 4002)
                await eventually(lambda: first.texts() == ["An answer"])
                await eventually(lambda: second.texts() == [WORDS, "An answer"])
                await eventually(lambda: b.commands()[0].state is CommandState.COMPLETED)
                assert second.results(4001) == []
                # The same packet again changes nothing on the air.
                await first.text(WORDS, 4001, to=PEER)
                await first.text("Second", 4003)
                await eventually(lambda: first.results(4003) == [ERROR.NONE], 15)
                assert b.radio.sent_texts() == [WORDS, "Second"]
                status = b.nodes.node(b.node.id).status
                assert len(status.sessions) == 2 and status.radio_ready
                with Projector(database) as projector:
                    while projector.run_once():
                        pass
                # Direct storage follows its switch. The channel saves both messages by default.
                stored, kept = b.stored(without="message_text"), b.stored()
                texts = (WORDS, "An answer", "Second")
                assert [words in kept for words in texts] == [keep, True, True]
                records = repr(b.commands()) + repr(b.nodes.nodes())
                for words in texts:
                    assert words not in stored and words not in caplog.text and words not in records
                shown = b"".join(item.SerializeToString() for item in first.received)
                crossed = _link_bytes(linked)
                # The text crosses the link in memory, and the secrets never do.
                assert WORDS.encode() in crossed and b"fictional" in shown
                pin = config_pb2.Config.BluetoothConfig(fixed_pin=BLUETOOTH_PIN)
                for secret in (WIFI.encode(), PRIVATE_KEY, MQTT_PASSWORD.encode(),
                               pin.SerializeToString()):  # fmt: skip
                    assert secret not in crossed and secret not in shown
                for name in (WIFI, PRIVATE_KEY.decode(), MQTT_PASSWORD, str(BLUETOOTH_PIN)):
                    assert name not in stored and name not in caplog.text and name not in records
            await eventually(lambda: not b.nodes.node(b.node.id).status.sessions)
            assert b.radio.connections == 1

    asyncio.run(scenario())


def test_an_app_send_uses_the_verified_channel_before_health_projection(database: Database) -> None:
    async def scenario() -> None:
        async with bench(database) as b, b.source(), App(b.port) as app:
            await app.handshake()
            # Simulate the projection still showing the startup report.
            with database.session() as session:
                health = session.get(SourceHealthRow, SOURCE)
                assert health is not None and health.payload["radio_channel_names"] == {
                    "0": "Fictional"
                }
                health.payload = {**health.payload, "radio_channel_names": {}}
            await app.text("First message", 4098)
            await eventually(lambda: app.results(4098) == [ERROR.NONE])
            with database.session() as session:
                channel = session.scalar(
                    select(ConversationRow.channel)
                    .join(MessageRow)
                    .where(MessageRow.packet_id == 4098)
                )
                assert channel == "Fictional"

    asyncio.run(scenario())


def test_a_stale_completion_never_replaces_the_snapshot_or_its_hidden_password(
    database: Database,
) -> None:
    async def scenario() -> None:
        async with bench(database) as b, b.source(), App(b.port) as app:
            await app.handshake()
            shown = next(item.config for item in app.received if item.config.HasField("network"))
            assert shown.network.wifi_ssid == "fictional" and not shown.network.wifi_psk
            await b.radio.send(mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)))
            await b.radio.send(mesh_pb2.FromRadio(config_complete_id=123))
            await b.radio.say("After stale completion", 4100)
            await eventually(lambda: app.texts() == ["After stale completion"])
            async with App(b.port) as second:
                await second.handshake()
                assert any(item.channel.settings.name == "Fictional" for item in second.received)
            change = admin_pb2.AdminMessage()
            change.set_config.CopyFrom(shown)
            change.set_config.network.ntp_server = "time.example"
            await app.admin(change, 4101, LOCAL)
            await eventually(lambda: app.results(4101) == [ERROR.NOT_AUTHORIZED])
            assert b.radio.packets == []
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            deadline = time.monotonic() + 10
            number = 4110
            while not b.radio.packets and time.monotonic() < deadline:
                number += 1
                await app.admin(change, number, LOCAL)
                await asyncio.sleep(0.3)
            sent = admin_pb2.AdminMessage.FromString(b.radio.packets[0].decoded.payload)
            assert sent.set_config.network.wifi_psk == WIFI == b.radio.wifi
            assert sent.set_config.network.ntp_server == "time.example"
            await eventually(lambda: app.results(number) == [ERROR.NONE])
            secrets = admin_pb2.AdminMessage()
            secrets.set_config.security.public_key = b"1" * 32
            await app.admin(secrets, 4150, LOCAL)
            await eventually(lambda: app.results(4150) == [ERROR.NOT_AUTHORIZED])
            with database.session() as session:
                written = session.scalars(
                    select(AuditRow).where(AuditRow.action == "virtual_node.write")
                ).all()
            assert {(row.target_id, row.result) for row in written} == {(b.node.id, "set_config")}
            # BunnyUI reads the changed settings back from the radio.
            await eventually(lambda: b.radio.completed == 2)

    asyncio.run(scenario())


def test_a_new_password_survives_a_second_save_before_the_radio_applied_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A routine probe is always due soon, and would still read the old password.
    monkeypatch.setattr(direct_source, "PROBE_INTERVAL_SECONDS", 0.5)
    monkeypatch.setattr(direct_source, "RESTART_PROBE_SECONDS", 0.5)

    async def scenario() -> None:
        async with bench(database) as b, b.source(), App(b.port) as app:
            await app.handshake()
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            b.radio.apply_seconds = 1.6
            change = admin_pb2.AdminMessage()
            change.set_config.network.wifi_enabled = True
            change.set_config.network.wifi_ssid = "fictional"
            change.set_config.network.wifi_psk = "fictional-new-password"
            # The service reads the permission with its next plan.
            await asyncio.sleep(0.6)
            await app.admin(change, 4160, LOCAL)
            await eventually(lambda: len(b.radio.packets) == 1)
            await asyncio.sleep(1.3)
            change.set_config.network.wifi_psk = ""
            await app.admin(change, 4161, LOCAL)
            await eventually(lambda: len(b.radio.packets) == 2)
            for packet in b.radio.packets:
                sent = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
                assert sent.set_config.network.wifi_psk == "fictional-new-password"
            await eventually(lambda: b.radio.wifi == "fictional-new-password")
            # The routine probes continue after the settings were read again.
            completed = b.radio.completed
            await eventually(lambda: b.radio.completed >= completed + 3, 10)

    asyncio.run(scenario())


@pytest.mark.parametrize("target", [None, f"!{PEER:08x}"])
def test_a_lost_radio_recovers_without_a_repeated_message(
    database: Database, target: str | None
) -> None:
    async def scenario() -> None:
        async with bench(database, target_node_id=target) as b, b.source(), App(b.port) as app:
            await app.handshake()
            await app.text("Before", 4201, to=PEER)
            await eventually(lambda: app.results(4201) == [ERROR.NONE])
            await b.radio.disappear()
            await eventually(lambda: any("lost" in n for n in app.notices()))
            await app.text("Lost", 4202, to=PEER)
            await eventually(lambda: app.results(4202) == [ERROR.NO_INTERFACE])
            await b.radio.listen()
            async with b.source():
                await eventually(lambda: "again" in app.notices()[-1])
                await app.text("After", 4203, to=PEER)
                await eventually(lambda: app.results(4203) == [ERROR.NONE], 15)
                assert b.radio.sent_texts() == ["Before", "After"]
                assert not app.closed

    asyncio.run(scenario())


def test_a_waiting_message_ends_with_its_session_and_never_leaves(database: Database) -> None:
    async def scenario() -> None:
        async with bench(database) as b:
            async with App(b.port) as early:
                await early.write(mesh_pb2.ToRadio(want_config_id=7))
                await eventually(lambda: early.closed)
            async with b.source(), App(b.port) as app:
                await app.handshake()
                await app.text("Sent at once", 4301, to=PEER)
                await app.text(WORDS, 4302, to=PEER)
                await eventually(lambda: app.results(4301) == [ERROR.NONE])
                # Pacing still holds the second message when the radio goes away.
                await eventually(lambda: len(b.commands()) == 2)
                assert b.radio.sent_texts() == ["Sent at once"]
                await b.radio.disappear()
                await eventually(lambda: app.results(4302) == [ERROR.NO_INTERFACE])
            await b.radio.listen()
            async with b.source():
                await eventually(
                    lambda: (
                        {item.state for item in b.commands()}
                        == {CommandState.COMPLETED, CommandState.REJECTED}
                    )
                )
                assert b.radio.sent_texts() == ["Sent at once"]

    asyncio.run(scenario())


def test_a_message_that_waits_too_long_is_ended_and_never_leaves(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(virtual_node_source, "CLIENT_EXPIRY", timedelta(seconds=1.5))

    async def scenario() -> None:
        async with bench(database) as b, b.source(), App(b.port) as app:
            await app.handshake()
            await app.text("Sent at once", 4311, to=PEER)
            await app.text(WORDS, 4312, to=PEER)
            await eventually(lambda: app.results(4312) == [ERROR.RATE_LIMIT_EXCEEDED], 10)
            assert app.results(4311) == [ERROR.NONE]
            # Longer than the pacing that held it.
            await asyncio.sleep(6)
            assert b.radio.sent_texts() == ["Sent at once"]
            states = {item.state for item in b.commands()}
            assert states == {CommandState.COMPLETED, CommandState.EXPIRED}

    asyncio.run(scenario())


def test_paused_sending_refuses_an_app_with_its_reason(database: Database) -> None:
    async def scenario() -> None:
        async with bench(database) as b, b.source(), App(b.port) as app:
            repository = PostgresCommandRepository(database)
            await app.handshake()
            control = repository.control()
            repository.set_paused(True, control.revision, "fixture", "pause", control.epoch)
            await app.text(WORDS, 4351, to=PEER)
            await eventually(lambda: app.results(4351) == [ERROR.NOT_AUTHORIZED])
            assert any("paused" in item for item in app.notices())
            assert b.commands() == [] and b.radio.packets == []

    asyncio.run(scenario())


def test_a_silent_target_ends_without_a_response_and_without_an_invention(
    database: Database,
) -> None:
    async def scenario() -> None:
        async with bench(database, target_node_id=f"!{PEER:08x}") as b, b.source():
            source = SourceRuntimeRepository(database).load(SOURCE, 2)
            b.radio.answering = False
            async with App(b.port) as app:
                await app.handshake()
                assert app.nodes() == {LOCAL, PEER}
                await app.request(portnums_pb2.POSITION_APP, 4401, PEER)
                await eventually(lambda: app.queued(4401))
                await asyncio.sleep(0.3)
                assert app.results(4401) == []
                command = b.commands()[0]
                # The radio had the request and its response period ended: no response, and
                # the app is told nothing that nobody observed.
                repository = PostgresCommandRepository(database)
                assert source.epoch is not None
                assert repository.settle_lost(
                    command.request.radio,
                    source.epoch,
                    cutoff=utc_now() + timedelta(minutes=10),
                    active=frozenset({4401}),
                )
                assert repository.get(command.request.id).state is CommandState.NO_RESPONSE
                await asyncio.sleep(0.3)
                assert app.results(4401) == [] and not app.closed
                assert command.request.target.native_id == f"!{PEER:08x}"
                assert command.request.radio.physical_id == f"!{LOCAL:08x}"
                assert command.state in {CommandState.DISPATCHED, CommandState.GATEWAY_HANDLED}
                await app.text("to all", 4402)
                await eventually(lambda: app.results(4402) == [ERROR.NOT_AUTHORIZED])
                # The target returns, and the same connection reaches it.
                b.radio.answering = True
                await app.text("direct", 4403, to=PEER)
                await eventually(lambda: app.results(4403) == [ERROR.NONE], 15)
                assert [item.to for item in b.radio.packets] == [PEER, PEER]

    asyncio.run(scenario())


def test_a_session_without_ownership_only_reads(database: Database) -> None:
    """The process that lost its ownership forwards for its apps, and writes nothing."""

    async def scenario() -> None:
        async with bench(database) as b, b.source() as worker, App(b.port) as app:
            await app.handshake()
            before = len(b.radio.outbound)
            b.owned[0] = False
            await b.radio.say("Still arriving", 4501)
            await eventually(lambda: app.texts() == ["Still arriving"])
            await app.text("Refused", 4502, to=PEER)
            await eventually(lambda: app.results(4502) == [ERROR.NO_INTERFACE])
            assert any("database" in item for item in app.notices())
            # Ownership that returns belongs to the next session, not to this one.
            b.owned[0] = True
            assert not worker.admission_allowed()
            await app.text("Refused", 4503, to=PEER)
            await eventually(lambda: app.results(4503) == [ERROR.NO_INTERFACE])
            assert len(b.radio.outbound) == before and b.radio.packets == []

    asyncio.run(scenario())


class DatabasePath:
    """A loopback path to the test database that a test can cut and restore.

    It has its own thread, because a test that waits for the database must not stop it.
    """

    def __init__(self, host: str, port: int) -> None:
        self.target, self.port, self.open = (host, port), 0, True
        self.streams: set[asyncio.StreamWriter] = set()
        self.loop = asyncio.new_event_loop()
        self.thread = Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        started = asyncio.run_coroutine_threadsafe(
            asyncio.start_server(self._connection, "127.0.0.1", 0), self.loop
        )
        self.server = started.result(5)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def __exit__(self, *_: object) -> None:
        self.cut()
        self.loop.call_soon_threadsafe(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    def cut(self) -> None:
        self.open = False

        def abort() -> None:
            for stream in tuple(self.streams):
                stream.transport.abort()

        self.loop.call_soon_threadsafe(abort)

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not self.open:
            writer.transport.abort()
            return
        inner_reader, inner = await asyncio.open_connection(*self.target)
        self.streams |= {writer, inner}

        async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            with suppress(OSError):
                while chunk := await source.read(65536):
                    sink.write(chunk)
                    await sink.drain()
            sink.close()

        await asyncio.gather(copy(reader, inner), copy(inner_reader, writer))
        self.streams -= {writer, inner}


def test_a_database_outage_keeps_forwarding_and_refuses_new_messages(database: Database) -> None:
    """The real processes: supervisor, source, and session service, without their database."""

    async def scenario() -> None:
        url = database.engine.url
        with database.session() as session:
            schema = session.scalar(text("SELECT current_schema()"))
        assert isinstance(schema, str) and url.host is not None and url.port is not None
        with TemporaryDirectory(prefix="bunny-") as name:
            directory = Path(name)
            with DatabasePath(url.host, url.port) as path:
                async with AppRadio() as radio:
                    seed(database, radio.port)
                    port = free_port()
                    nodes = PostgresVirtualNodeRepository(database)
                    nodes.create(
                        VirtualNodeSettings("Owned endpoint", SOURCE, port, enabled=True),
                        "fixture",
                        "create",
                    )
                    reached = Database(url.set(host="127.0.0.1", port=path.port), schema=schema)
                    config = Config(
                        reached.engine.url,
                        "unused",
                        fixture_mode=False,
                        runtime_dir=directory,
                        observation_fingerprint_key_file=observation_key_file(directory),
                    )
                    supervisor = SourceSupervisor(config, reached)
                    keeper = VirtualNodeKeeper(config, reached, lambda: supervisor.acquired_before)
                    stop = Event()
                    keeper.start(stop)
                    running = asyncio.create_task(asyncio.to_thread(supervisor.run, stop))
                    try:
                        await _until(lambda: _ready(nodes), 30)
                        source = SourceRuntimeRepository(database).load(SOURCE, 2)
                        await prepared(database, source)
                        async with App(port) as app:
                            await app.handshake()
                            await app.text("Before", 4601, to=PEER)
                            await eventually(lambda: app.results(4601) == [ERROR.NONE], 15)
                            path.cut()
                            # Longer than the lease and the supervisor's own reconnection.
                            for number in range(8):
                                await radio.say(f"During {number}", 4610 + number)
                                await eventually(lambda n=number: f"During {n}" in app.texts())
                                await asyncio.sleep(1)
                            await app.text("Refused", 4602, to=PEER)
                            await eventually(lambda: app.results(4602) == [ERROR.NO_INTERFACE], 15)
                            assert radio.sent_texts() == ["Before"] and radio.connections == 1
                            path.open = True
                            await _until(lambda: radio.connections == 2 and _ready(nodes), 40)
                            await app.text("After", 4603, to=PEER)
                            await eventually(lambda: bool(app.results(4603)), 20)
                            assert app.results(4603) == [ERROR.NONE]
                            assert radio.sent_texts() == ["Before", "After"] and not app.closed
                            assert app.texts() == [f"During {number}" for number in range(8)]
                    finally:
                        stop.set()
                        await running
                        await asyncio.to_thread(keeper.join)
                        reached.dispose()
            assert not socket_path(directory).exists()

    asyncio.run(scenario())


def _ready(nodes: PostgresVirtualNodeRepository) -> bool:
    return all(item.status.radio_ready for item in nodes.nodes())


async def _until(predicate: Callable[[], bool], timeout: float) -> None:
    async with asyncio.timeout(timeout):
        while not await asyncio.to_thread(predicate):
            await asyncio.sleep(0.2)


def test_the_app_request_limits() -> None:
    assert virtual_node_source.CLIENT_EXPIRY.total_seconds() == 60


NAMEABLE = OwnerQualification("tcp", mesh_pb2.PORTDUINO, "2.8.3.65961e2", 0)
TESTED: TestedRadios = {"name": {NAMEABLE: None}}


class NamedRadio(AppRadio):
    """An app radio that also reads and stores its own name."""

    def __init__(self) -> None:
        super().__init__()
        self.owner = mesh_pb2.User(
            id=f"!{LOCAL:08x}", long_name="Meadow", short_name="MDW", public_key=bytes(range(32))
        )

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        values = super()._handshake(nonce)
        for value in values:
            if value.HasField("metadata"):
                value.metadata.hw_model = mesh_pb2.PORTDUINO
                value.metadata.firmware_version = NAMEABLE.firmware
            elif value.HasField("node_info") and value.node_info.num == LOCAL:
                value.node_info.user.CopyFrom(self.owner)
        device = mesh_pb2.FromRadio()
        device.config.device.role = config_pb2.Config.DeviceConfig.CLIENT
        values.insert(1, device)
        return values

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        if packet.decoded.portnum != portnums_pb2.ADMIN_APP:
            await super().on_command(writer, packet)
            return
        self.packets.append(packet)
        admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
        answer = mesh_pb2.FromRadio()
        setattr(answer.packet, "from", LOCAL)
        answer.packet.to, answer.packet.decoded.request_id = LOCAL, packet.id
        if admin.get_owner_request:
            answer.packet.decoded.portnum = portnums_pb2.ADMIN_APP
            answer.packet.decoded.payload = admin_pb2.AdminMessage(
                get_owner_response=self.owner
            ).SerializeToString()
        else:
            if admin.HasField("set_owner"):
                self.owner.CopyFrom(admin.set_owner)
            answer.packet.decoded.portnum = portnums_pb2.ROUTING_APP
            answer.packet.decoded.payload = mesh_pb2.Routing(
                error_reason=ERROR.NONE
            ).SerializeToString()
        await self.reply(writer, [answer])

    def administered(self) -> list[str | None]:
        return [
            admin_pb2.AdminMessage.FromString(item.decoded.payload).WhichOneof("payload_variant")
            for item in self.packets
            if item.decoded.portnum == portnums_pb2.ADMIN_APP
        ]


def test_a_name_change_shares_the_radio_with_an_app_and_waits_for_its_batch(
    database: Database,
) -> None:
    async def scenario() -> None:
        qualified = TESTED
        async with bench(database, NamedRadio) as b, b.source(qualified=qualified) as worker:
            radio = b.radio
            assert isinstance(radio, NamedRadio)
            target = mesh_node_id(worker.settings.network_id, LOCAL)
            base = f"/nodes/{target}/management"
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            with open_harness(
                database,
                owner_management_service=OwnerService(PostgresOwnerManagement(database, qualified)),
            ) as api:
                async with App(b.port) as app:
                    await app.handshake()
                    assert worker.serves_apps
                    enroll(api, base, True)
                    await asyncio.sleep(0.6)
                    await app.admin(admin_pb2.AdminMessage(begin_edit_settings=True), 4201, LOCAL)
                    await eventually(lambda: radio.administered() == ["begin_edit_settings"])
                    reading = post(api, base + "/reads", {"source_id": SOURCE}, 202)
                    await asyncio.sleep(2.5)
                    assert api.read("/management/operations/" + reading["id"])["state"] == "queued"
                    assert radio.administered() == ["begin_edit_settings"]
                    await app.admin(admin_pb2.AdminMessage(commit_edit_settings=True), 4202, LOCAL)
                    read = await receipt(api, reading)
                    assert read["state"] == "verified", read
                    edit = {
                        "source_id": SOURCE,
                        "revision": read["snapshot"]["revision"],
                        "long_name": "Meadow Base",
                    }
                    saved = await receipt(api, post(api, base + "/changes", edit, 202))
                    assert saved["state"] == "verified", saved
                    assert radio.owner.long_name == "Meadow Base"
                    # The app keeps its connection, and none of the private replies reach it.
                    await app.text(WORDS, 4203, to=PEER)
                    await eventually(lambda: app.results(4203) == [ERROR.NONE])
                    assert all(
                        item.packet.decoded.portnum != portnums_pb2.ADMIN_APP
                        for item in app.received
                    )

                async def shown() -> str:
                    async with App(b.port) as later:
                        await later.handshake()
                        return next(
                            item.node_info.user.long_name
                            for item in later.received
                            if item.HasField("node_info") and item.node_info.num == LOCAL
                        )

                deadline = time.monotonic() + 8
                while (name := await shown()) != "Meadow Base":
                    assert time.monotonic() < deadline, name
                    await asyncio.sleep(0.5)

    asyncio.run(scenario())


def test_a_name_change_waits_until_the_settings_of_an_app_are_read_again(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims: list[float] = []
    claim = PostgresOwnerManagement.claim

    def noted(
        self: PostgresOwnerManagement, profile: OwnerProfile, generation: int, epoch: str
    ) -> OwnerJob | None:
        claims.append(time.monotonic())
        return claim(self, profile, generation, epoch)

    async def scenario() -> None:
        qualified = TESTED
        async with (
            bench(database, NamedRadio) as b,
            b.source(qualified=qualified),
            App(b.port) as app,
        ):
            radio = b.radio
            assert isinstance(radio, NamedRadio)
            await app.handshake()
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            await asyncio.sleep(0.6)
            monkeypatch.setattr(PostgresOwnerManagement, "claim", noted)
            await eventually(lambda: bool(claims))
            saved = admin_pb2.AdminMessage(set_owner=mesh_pb2.User(long_name="Meadow Hut"))
            await app.admin(saved, 4201, LOCAL)
            await eventually(lambda: radio.administered() == ["set_owner"])
            # The radio needs time to apply a change, so what BunnyUI knows can be old until then.
            since = time.monotonic() + 0.2
            await asyncio.sleep(virtual_node_source.APPLY_SECONDS - 0.4)
            assert [at for at in claims if at > since] == []
            await eventually(lambda: claims[-1] > since)

    asyncio.run(scenario())


def test_an_app_hears_that_the_settings_are_in_use(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    looking, answered = Event(), Event()

    def stuck(*_: object) -> None:
        looking.set()
        answered.wait(10)

    async def scenario() -> None:
        async with (
            bench(database, NamedRadio) as b,
            b.source(qualified=TESTED),
            App(b.port) as app,
        ):
            radio = b.radio
            assert isinstance(radio, NamedRadio)
            await app.handshake()
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            await asyncio.sleep(0.6)
            monkeypatch.setattr(virtual_node_source, "BUSY_SECONDS", 0.2)
            monkeypatch.setattr(PostgresOwnerManagement, "claim", stuck)
            try:
                await eventually(looking.is_set)
                await app.admin(admin_pb2.AdminMessage(begin_edit_settings=True), 4201, LOCAL)
                await eventually(lambda: app.results(4201) == [ERROR.RATE_LIMIT_EXCEEDED])
                assert radio.administered() == []
            finally:
                answered.set()

    asyncio.run(scenario())


def test_an_app_can_change_settings_while_the_collector_looks_for_a_name_change(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    looking, answered = Event(), Event()
    claim = PostgresOwnerManagement.claim

    def slow_claim(
        self: PostgresOwnerManagement, profile: OwnerProfile, generation: int, epoch: str
    ) -> OwnerJob | None:
        looking.set()
        answered.wait(10)
        return claim(self, profile, generation, epoch)

    async def scenario() -> None:
        qualified = TESTED
        async with (
            bench(database, NamedRadio) as b,
            b.source(qualified=qualified),
            App(b.port) as app,
        ):
            radio = b.radio
            assert isinstance(radio, NamedRadio)
            await app.handshake()
            b.nodes.set_administration(b.node.id, b.node.revision, True, "admin", "allow")
            # The service reads the permission with its next plan.
            await asyncio.sleep(0.6)
            monkeypatch.setattr(PostgresOwnerManagement, "claim", slow_claim)
            try:
                await eventually(looking.is_set)
                await app.admin(admin_pb2.AdminMessage(begin_edit_settings=True), 4201, LOCAL)
                await asyncio.sleep(0.5)
                assert app.results(4201) == []
                assert radio.administered() == []
            finally:
                answered.set()
            await eventually(lambda: radio.administered() == ["begin_edit_settings"])

    asyncio.run(scenario())
