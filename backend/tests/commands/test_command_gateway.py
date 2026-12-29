"""Real collector, queue, framing, and PostgreSQL over an owned loopback gateway."""

import asyncio
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from bunnyui.domain.auth import ALL_PERMISSIONS, Principal
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import Command, CommandEvidence, CommandState
from bunnyui.domain.observations import NodeNotFound, utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime import direct_source
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.services.commands import CommandService
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.projector import Projector
from bunnyui_meshtastic.generated.meshtastic import config_pb2, mesh_pb2, portnums_pb2
from sqlalchemy import select

from backend.tests.direct.fake_gateway import LOCAL, NEIGHBOR, PEER, FakeGateway
from backend.tests.direct.test_runtime import (
    SOURCE,
    SupervisorClock,
    collector,
    eventually,
    project,
    running,
    seed,
)

pytestmark = pytest.mark.integration
OWNER = Principal("fictional-owner", "session", "fixture", ALL_PERMISSIONS)


class CommandGateway(FakeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[mesh_pb2.MeshPacket] = []
        self.drop_reply = False
        self.withhold_reply = False
        # A held probe answers with its identity, and completes only after the release.
        self.hold_probe = False
        self.release = asyncio.Event()

    async def reply(self, writer: asyncio.StreamWriter, messages: list[mesh_pb2.FromRadio]) -> None:
        if not self.hold_probe or messages[0].WhichOneof("payload_variant") != "my_info":
            await super().reply(writer, messages)
            return
        await super().reply(writer, messages[:1])

        async def finish() -> None:
            await self.release.wait()
            await FakeGateway.reply(self, writer, messages[1:])

        # The radio keeps reading its connection while its configuration response waits.
        task = asyncio.create_task(finish())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        values = super()._handshake(nonce)
        values[4:4] = [
            mesh_pb2.FromRadio(
                config=config_pb2.Config(
                    lora=config_pb2.Config.LoRaConfig(
                        hop_limit=3,
                        tx_enabled=True,
                    )
                )
            ),
            mesh_pb2.FromRadio(channel={"index": 0, "role": 1, "settings": {"name": "Fictional"}}),
        ]
        return values

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        self.commands.append(packet)
        if self.drop_reply:
            writer.close()
            await writer.wait_closed()
            return
        if not self.withhold_reply:
            await self.reply(writer, [self.answer(packet)])

    def answer(self, packet: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        """Build the target's reply to one command, as the radio receives it over LoRa now."""
        if packet.decoded.portnum == portnums_pb2.TRACEROUTE_APP:
            payload = mesh_pb2.RouteDiscovery(
                route=[NEIGHBOR],
                route_back=[NEIGHBOR],
            ).SerializeToString()
        else:
            payload = mesh_pb2.Position(
                latitude_i=420000000,
                longitude_i=-830000000,
                precision_bits=32,
            ).SerializeToString()
        reply = self.live_packet(packet.decoded.portnum, payload, (packet.id + 1) & 0xFFFFFFFF or 1)
        reply.packet.to = LOCAL
        reply.packet.decoded.request_id = packet.id
        return reply


async def prepared(database: Database, source: RuntimeSource) -> CommandService:
    target = mesh_node_id(source.settings.network_id, PEER)
    routes = PostgresCommandRoutes(database)
    with Projector(database) as projector:

        def ready() -> bool:
            projector.run_once()
            try:
                result = routes.capabilities(target)
            except NodeNotFound:
                return False
            return bool(result.sources and result.sources[0].ready)

        await eventually(ready)
    repository = PostgresCommandRepository(database)
    control = repository.control()
    if control.paused:
        repository.set_paused(False, control.revision, "fixture", str(uuid4()), control.epoch)
    return CommandService(repository, routes)


def submit(service: CommandService, source: RuntimeSource, operation: Operation) -> Command:
    assert source.epoch is not None
    return service.submit(
        OWNER,
        node_id=mesh_node_id(source.settings.network_id, PEER),
        source_id=SOURCE,
        operation=operation,
        epoch=source.epoch,
        request_key=str(uuid4()),
        ttl_seconds=30,
    )


def test_traceroute_uses_the_existing_connection_and_keeps_directional_result(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with CommandGateway() as gateway:
            sources = seed(database, gateway.port)
            source = sources.start_generation(SOURCE, 2)
            worker = collector(database, source, tmp_path / "spool")
            async with running(worker):
                service = await prepared(database, source)
                command = submit(service, source, Operation.TRACEROUTE)
                repository = PostgresCommandRepository(database)
                await eventually(
                    lambda: repository.get(command.request.id).state is CommandState.COMPLETED
                )
                result = repository.get(command.request.id)
                assert gateway.connections == 1 and len(gateway.commands) == 1
                assert (
                    getattr(gateway.commands[0], "from") == LOCAL and gateway.commands[0].to == PEER
                )
                assert result.request.radio.physical_id == f"!{LOCAL:08x}"
                route = result.evidence[-1].traceroute
                assert route is not None
                assert route.forward == route.reverse == (NEIGHBOR,)
                assert result.evidence[-1].authenticity != "public_key_verified"
                assert result.dispatch is not None and route.request_id == result.dispatch.packet_id

    asyncio.run(check())


@dataclass
class InFlight:
    """One dispatched command whose target has not answered yet."""

    gateway: CommandGateway
    worker: DirectCollector
    task: asyncio.Task[None]
    repository: PostgresCommandRepository
    command_id: str
    clock: SupervisorClock

    def state(self) -> CommandState:
        return self.repository.get(self.command_id).state

    async def start_held_probe(self) -> None:
        """Reach the production probe interval, and hold the radio's answer to the probe."""
        self.gateway.hold_probe = True
        self.clock.advance(direct_source.PROBE_INTERVAL_SECONDS + 1)
        await eventually(lambda: self.worker.health.probe_active)

    async def finish_probe(self) -> None:
        self.gateway.release.set()
        await eventually(lambda: not self.worker.health.probe_active)


@asynccontextmanager
async def in_flight(
    database: Database, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[InFlight]:
    clock = SupervisorClock()
    monkeypatch.setattr(direct_source, "time", clock)
    async with CommandGateway() as gateway:
        gateway.withhold_reply = True
        source = seed(database, gateway.port).start_generation(SOURCE, 2)
        worker = collector(database, source, directory)
        async with running(worker) as task:
            command = submit(await prepared(database, source), source, Operation.REQUEST_POSITION)
            repository = PostgresCommandRepository(database)
            await eventually(lambda: len(gateway.commands) == 1)
            yield InFlight(gateway, worker, task, repository, command.request.id, clock)
            assert gateway.connections == len(gateway.commands) == 1


def ingest_classes(database: Database, packet_id: int) -> set[str]:
    with database.session() as session:
        return {
            row.ingest_class
            for row in session.scalars(select(IngestionReceiptRow))
            if row.admitted_payload["packet_id"] == packet_id
        }


@pytest.mark.parametrize("delivery", ["during", "after"])
def test_an_rf_reply_received_during_a_periodic_probe_completes_its_command(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    async def check() -> None:
        async with in_flight(database, tmp_path / "spool", monkeypatch) as bench:
            await bench.start_held_probe()
            reply = bench.gateway.answer(bench.gateway.commands[0])
            if delivery == "during":
                await bench.gateway.send(reply)
                await eventually(
                    lambda: ingest_classes(database, reply.packet.id) == {"device_cache"}
                )
                assert bench.state() is CommandState.DISPATCHED
                await bench.finish_probe()
            else:
                # The radio received the reply before it finished answering the probe.
                reply.packet.rx_time = int(utc_now().timestamp())
                await asyncio.sleep(1.2)
                await bench.finish_probe()
                await bench.gateway.send(reply)
            await eventually(lambda: bench.state() is CommandState.COMPLETED)
            # The command has its answer, and the general observation stays conservative.
            await eventually(lambda: ingest_classes(database, reply.packet.id) == {"device_cache"})
            evidence = bench.repository.get(bench.command_id).evidence[-1]
            assert not evidence.via_mqtt and evidence.origin_id == f"!{PEER:08x}"

    asyncio.run(check())


def test_a_local_rate_limit_report_during_a_probe_ends_its_command(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with in_flight(database, tmp_path / "spool", monkeypatch) as bench:
            await bench.start_held_probe()
            refusal = mesh_pb2.MeshPacket(id=7654, to=LOCAL)
            setattr(refusal, "from", LOCAL)
            refusal.decoded.portnum = portnums_pb2.ROUTING_APP
            refusal.decoded.request_id = bench.gateway.commands[0].id
            refusal.decoded.payload = mesh_pb2.Routing(
                error_reason=mesh_pb2.Routing.RATE_LIMIT_EXCEEDED
            ).SerializeToString()
            await bench.gateway.send(mesh_pb2.FromRadio(packet=refusal))
            await asyncio.sleep(0.3)
            await bench.finish_probe()
            await eventually(lambda: bench.state() is CommandState.REJECTED)
            command = bench.repository.get(bench.command_id)
            assert command.rate_limited and command.evidence[-1].authenticity == "unverified"

    asyncio.run(check())


def test_a_lost_gateway_is_reported_only_after_its_queued_reply_is_recorded(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        started, proceed = threading.Event(), threading.Event()
        record = PostgresCommandRepository.add_evidence

        def delayed(
            repository: PostgresCommandRepository,
            command_id: str,
            evidence: CommandEvidence,
            epoch: str,
        ) -> Command:
            started.set()
            assert proceed.wait(timeout=20)
            return record(repository, command_id, evidence, epoch)

        monkeypatch.setattr(PostgresCommandRepository, "add_evidence", delayed)
        async with in_flight(database, tmp_path / "spool", monkeypatch) as bench:
            try:
                await bench.gateway.send(bench.gateway.answer(bench.gateway.commands[0]))
                assert await asyncio.to_thread(started.wait, 8)
                await bench.gateway.disappear()
                # The collector has seen the loss by now, and waits for the slow database.
                await asyncio.sleep(1)
                assert not bench.task.done()
                await bench.worker.report()
                project(database)
                bench.repository.sweep()
                assert bench.state() is CommandState.DISPATCHED
                assert bench.worker.transport_state == "connected"
            finally:
                proceed.set()
            await asyncio.wait_for(asyncio.shield(bench.task), 8)
            assert bench.state() is CommandState.COMPLETED
            assert bench.worker.health.state == "upstream_unavailable"
            assert bench.worker.health.code == "disconnected"

    asyncio.run(check())


def test_gateway_loss_and_replacement_do_not_retransmit_an_unknown_command(
    database: Database,
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with CommandGateway() as gateway:
            sources = seed(database, gateway.port)
            first = sources.start_generation(SOURCE, 2)
            worker = collector(database, first, tmp_path / "first")
            repository = PostgresCommandRepository(database)
            async with running(worker) as task:
                service = await prepared(database, first)
                gateway.drop_reply = True
                command = submit(service, first, Operation.REQUEST_POSITION)
                await eventually(lambda: len(gateway.commands) == 1)
                await asyncio.wait_for(asyncio.shield(task), 8)
            assert repository.get(command.request.id).state is CommandState.OUTCOME_UNKNOWN
            gateway.drop_reply = False
            second = sources.start_generation(SOURCE, 2)
            replacement = collector(database, second, tmp_path / "replacement")
            async with running(replacement):
                service = await prepared(database, second)
                next_command = submit(service, second, Operation.REQUEST_POSITION)
                await asyncio.sleep(2.1)
                assert gateway.connections == 2 and len(gateway.commands) == 1
                assert repository.get(command.request.id).state is CommandState.OUTCOME_UNKNOWN
                queued = repository.get(next_command.request.id)
                assert queued.state is CommandState.QUEUED and queued.earliest_send_at is not None

    asyncio.run(check())
