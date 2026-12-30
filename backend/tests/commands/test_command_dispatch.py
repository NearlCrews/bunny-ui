"""The owning connection writes once, including interrupted commits and weak-link failures."""

import asyncio
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

import pytest
from bunnyui.domain.command_routing import BROADCAST_ID, ChannelMessage, CommandRadio, Operation
from bunnyui.domain.commands import (
    Command,
    CommandEvidence,
    CommandState,
    EvidenceKind,
    close_response_period,
    record_evidence,
    settle_lost_dispatch,
)
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.runtime import command_dispatch
from bunnyui.runtime.command_dispatch import CommandDispatcher
from bunnyui.runtime.command_evidence import received_evidence
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.generated.meshtastic import (
    config_pb2,
    mesh_pb2,
    module_config_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_direct.transport import RadioTransportError
from sqlalchemy.exc import SQLAlchemyError

from backend.tests.commands.test_command_domain import (
    GENERATION,
    NOW,
    PACKET,
    RADIO_ID,
    TARGET_ID,
    after,
    pacing,
    queued,
    request,
    send,
    sent,
    target,
)
from backend.tests.commands.test_command_wire import reply_packet


def source() -> RuntimeSource:
    return RuntimeSource(
        "radio-source",
        1,
        GENERATION,
        "synthetic-client",
        DirectSettings(
            "Fictional radio",
            "net-a",
            "tcp",
            "fictional.invalid",
            RADIO_ID,
            enabled=True,
        ),
        None,
        (),
        "00000000-0000-0000-0000-000000000001",
    )


def session() -> RadioSession:
    radio = RadioSession(RADIO_ID, nonce_factory=lambda: 42)
    radio.start()
    verify(radio, 42, NOW)
    return radio


def verify(radio: RadioSession, nonce: int, at: datetime) -> None:
    """Answer one configuration request of the session completely."""
    for value in (
        mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=int(RADIO_ID[1:], 16))),
        mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")),
        mesh_pb2.FromRadio(
            config=config_pb2.Config(
                lora=config_pb2.Config.LoRaConfig(
                    hop_limit=3,
                    tx_enabled=True,
                )
            )
        ),
        mesh_pb2.FromRadio(channel={"index": 0, "role": 1}),
        mesh_pb2.FromRadio(config_complete_id=nonce),
    ):
        radio.consume(value.SerializeToString(), at)


@dataclass(frozen=True)
class Claim:
    selected_for_mqtt: bool
    channels: frozenset[int]
    mqtt_channels: frozenset[int]


def settled(
    command: Command, radio: CommandRadio, cutoff: datetime, active: frozenset[int]
) -> Command:
    """Apply the contract of `settle_lost` to one dispatched command of the present session."""
    assert command.dispatch is not None
    if command.terminal:
        return command
    if command.dispatch.packet_id not in active:
        return settle_lost_dispatch(command, lost_generation=radio.generation, at=cutoff)
    if cutoff >= command.dispatch.at + command.request.response_timeout:
        return close_response_period(command, cutoff)
    return command


class Repository:
    def __init__(self, events: list[str]) -> None:
        self.command = sent(request(operation=Operation.REQUEST_POSITION))
        self.events = events
        self.claimed = False
        self.claims: list[Claim] = []
        self.before_claim: Callable[[], None] = lambda: None
        self.after_claim: Callable[[], None] = lambda: None
        self.before_settle: Callable[[], None] = lambda: None
        self.after_settle: Callable[[], None] = lambda: None
        self.before_record: Callable[[], None] = lambda: None
        self.on_record: Callable[[], None] = lambda: None
        self.before_fail: Callable[[], None] = lambda: None

    def claim_next(
        self,
        radio: CommandRadio,
        epoch: str,
        *,
        channels: frozenset[int],
        mqtt_channels: frozenset[int],
        held: frozenset[str] = frozenset(),
    ) -> Command | None:
        self.claims.append(Claim(radio.selected_for_mqtt, channels, mqtt_channels))
        self.before_claim()
        if self.claimed:
            return None
        self.claimed = True
        self.events.append("commit")
        self.after_claim()
        return self.command

    def settle_lost(
        self, radio: CommandRadio, epoch: str, *, cutoff: datetime, active: frozenset[int]
    ) -> int:
        self.before_settle()
        before = self.command
        if self.claimed:
            self.command = settled(before, radio, cutoff, active)
        self.after_settle()
        return int(self.command is not before)

    def end_session(self, radio: CommandRadio, epoch: str) -> int:
        self.events.append("end")
        if self.claimed:
            self.command = settle_lost_dispatch(
                self.command, lost_generation=radio.generation, at=NOW
            )
        return int(self.claimed)

    def fail_dispatch(self, command_id: str, radio: CommandRadio, epoch: str) -> Command:
        self.before_fail()
        self.events.append("unknown")
        self.command = settle_lost_dispatch(self.command, lost_generation=radio.generation, at=NOW)
        return self.command

    def add_evidence(self, command_id: str, evidence: CommandEvidence, epoch: str) -> Command:
        self.before_record()
        self.events.append("record")
        self.command = record_evidence(self.command, evidence).command
        self.on_record()
        return self.command


class Writer:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.payloads: list[bytes] = []
        self.after_write: Callable[[], None] = lambda: None
        self.fail = False

    async def write(self, payload: bytes) -> None:
        self.events.append("write")
        self.payloads.append(payload)
        if self.fail:
            raise RadioTransportError("disconnected")
        self.after_write()


def deliver_reply(dispatcher: CommandDispatcher, at: datetime = NOW) -> None:
    """Hand over the matching reply, as the collector does after it reads one frame."""
    packet = reply_packet()
    value = decode_packet(
        packet,
        NOW,
        receiver_id=int(RADIO_ID[1:], 16),
        channel="Fictional",
        decoded_by_radio=True,
    ).observation
    assert value is not None
    dispatcher.observe(mesh_pb2.FromRadio(packet=packet).SerializeToString(), (value,), at)


def test_dispatch_commits_before_one_write_and_records_a_response() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        packet = reply_packet()
        # Feed the real wire decoder the same typed metadata it uses in a collector.
        value = decode_packet(
            packet,
            NOW,
            receiver_id=int(RADIO_ID[1:], 16),
            channel="Fictional",
            decoded_by_radio=True,
        ).observation
        assert value is not None
        writer.after_write = lambda: dispatcher.observe(
            mesh_pb2.FromRadio(packet=packet).SerializeToString(),
            (value,),
            NOW,
        )
        loop = asyncio.get_running_loop()

        def stop_after_record() -> None:
            loop.call_soon_threadsafe(stop.set)

        repository.on_record = stop_after_record
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=2)
        assert events[:2] == ["commit", "write"] and len(writer.payloads) == 1
        assert repository.command.state is CommandState.COMPLETED

    asyncio.run(check())


def test_weak_link_write_failure_is_unknown_and_is_never_written_twice() -> None:
    async def check() -> None:
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        writer.fail = True
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, asyncio.Event()), timeout=2)
        assert (
            len(writer.payloads) == 1 and repository.command.state is CommandState.OUTCOME_UNKNOWN
        )
        assert events.index("commit") < events.index("write") < events.index("unknown")

    asyncio.run(check())


def test_lost_ownership_after_commit_does_not_write_to_radio() -> None:
    async def check() -> None:
        events: list[str] = []
        owned = True

        def lose() -> None:
            nonlocal owned
            owned = False

        repository, writer = Repository(events), Writer(events)
        repository.after_claim = lose
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: owned, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, asyncio.Event()), timeout=2)
        assert writer.payloads == [] and repository.command.state is CommandState.OUTCOME_UNKNOWN

    asyncio.run(check())


def test_database_failure_after_commit_has_no_wire_write_and_settles_unknown() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()

        def uncertain() -> None:
            loop.call_soon_threadsafe(stop.set)
            raise SQLAlchemyError("Synthetic lost commit response")

        repository.after_claim = uncertain
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=2)
        assert writer.payloads == [] and repository.command.state is CommandState.OUTCOME_UNKNOWN

    asyncio.run(check())


def test_a_claim_returned_at_expiry_does_not_write_to_radio() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        now = NOW

        def expire() -> None:
            nonlocal now
            now = repository.command.request.expires_at

        def stop_after_refusal() -> None:
            loop.call_soon_threadsafe(stop.set)

        repository.after_claim = expire
        repository.before_fail = stop_after_refusal
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: now
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=2)
        assert writer.payloads == [] and events == ["commit", "unknown", "end"]

    asyncio.run(check())


def test_cancel_during_database_claim_waits_for_commit_before_settling_session() -> None:
    async def check() -> None:
        events: list[str] = []
        started, release = threading.Event(), threading.Event()
        repository, writer = Repository(events), Writer(events)

        def blocked() -> None:
            started.set()
            assert release.wait(timeout=2)

        repository.before_claim = blocked
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        running = asyncio.create_task(dispatcher.run(writer, asyncio.Event()))
        assert await asyncio.to_thread(started.wait, 1)
        running.cancel()
        await asyncio.sleep(0)
        release.set()
        result = await asyncio.gather(running, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert events == ["commit", "end"] and writer.payloads == []
        assert repository.command.state is CommandState.OUTCOME_UNKNOWN

    asyncio.run(check())


def test_unverified_or_probing_session_does_not_claim_a_command() -> None:
    async def check() -> None:
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        radio = session()
        radio.probe()
        stop = asyncio.Event()
        dispatcher = CommandDispatcher(
            repository,
            replace(source(), epoch=None),
            radio,
            lambda: True,
            poll_seconds=0.01,
            clock=lambda: NOW,
        )
        await dispatcher.run(writer, stop)
        assert events == []
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        running = asyncio.create_task(dispatcher.run(writer, stop))
        await asyncio.sleep(0.02)
        stop.set()
        await running
        assert events == [] and writer.payloads == []

    asyncio.run(check())


@pytest.mark.parametrize("ending", ["stop", "cancel"])
def test_a_queued_reply_is_recorded_before_the_session_is_settled(ending: str) -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=60, clock=lambda: NOW
        )
        running = asyncio.create_task(dispatcher.run(writer, stop))

        def reply_and_end() -> None:
            deliver_reply(dispatcher)
            if ending == "stop":
                stop.set()
            else:
                running.cancel()

        writer.after_write = reply_and_end
        await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), timeout=5)
        assert running.cancelled() == (ending == "cancel")
        assert events == ["commit", "write", "record", "end"]
        assert repository.command.state is CommandState.COMPLETED

    asyncio.run(check())


def test_repeated_cancellation_waits_for_the_evidence_that_is_being_recorded() -> None:
    async def check() -> None:
        events: list[str] = []
        started, release = threading.Event(), threading.Event()
        repository, writer = Repository(events), Writer(events)

        def blocked() -> None:
            started.set()
            assert release.wait(timeout=5)

        repository.before_record = blocked
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        writer.after_write = lambda: deliver_reply(dispatcher)
        running = asyncio.create_task(dispatcher.run(writer, asyncio.Event()))
        assert await asyncio.to_thread(started.wait, 2)
        for _ in range(2):
            running.cancel()
            await asyncio.sleep(0.02)
            assert not running.done() and events == ["commit", "write"]
        release.set()
        await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), timeout=5)
        assert running.cancelled()
        assert events[-1] == "end" and events.count("end") == events.count("write") == 1
        assert repository.command.state is CommandState.COMPLETED

    asyncio.run(check())


@pytest.mark.parametrize("write_fails", [False, True])
def test_the_final_drain_is_bounded_and_still_settles(
    monkeypatch: pytest.MonkeyPatch, write_fails: bool
) -> None:
    monkeypatch.setattr(command_dispatch, "FINAL_DRAIN_SECONDS", 0)

    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=60, clock=lambda: NOW
        )

        def reply_and_stop() -> None:
            deliver_reply(dispatcher)
            stop.set()

        writer.fail = write_fails
        writer.after_write = reply_and_stop
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert events == ["commit", "write", "end"]
        assert repository.command.state is CommandState.OUTCOME_UNKNOWN

    asyncio.run(check())


def test_a_database_failure_does_not_discard_a_received_reply() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        failures = [SQLAlchemyError("Synthetic outage")]

        def fail_once() -> None:
            if failures:
                raise failures.pop()

        def stop_after_record() -> None:
            loop.call_soon_threadsafe(stop.set)

        repository.before_record = fail_once
        repository.on_record = stop_after_record
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        writer.after_write = lambda: deliver_reply(dispatcher)
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert not failures and len(writer.payloads) == 1
        assert repository.command.state is CommandState.COMPLETED

    asyncio.run(check())


def test_a_reply_that_arrives_during_settlement_keeps_its_response_period_open() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        now = NOW
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: now
        )

        def nearly_over() -> None:
            nonlocal now
            now = after(59.4)
            repository.before_settle = delayed

        def delayed() -> None:
            # The evidence pass is over. The database now takes until after the deadline.
            nonlocal now
            repository.before_settle = lambda: None
            loop.call_soon_threadsafe(deliver_reply, dispatcher, after(59.5))
            now = after(60.1)

        def stop_after_record() -> None:
            loop.call_soon_threadsafe(stop.set)

        writer.after_write = nearly_over
        repository.on_record = stop_after_record
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert repository.command.state is CommandState.COMPLETED
        assert len(writer.payloads) == 1

    asyncio.run(check())


def test_the_owner_ends_a_response_period_after_its_radio_stops_transmitting() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        now = NOW
        radio = session()
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: now
        )

        def disable_and_wait() -> None:
            nonlocal now
            radio.command_tx_enabled = False
            now = after(60)

        def stop_when_ended() -> None:
            if repository.command.terminal:
                loop.call_soon_threadsafe(stop.set)

        writer.after_write = disable_and_wait
        repository.after_settle = stop_when_ended
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert repository.command.state is CommandState.NO_RESPONSE

    asyncio.run(check())


def heard_reply(at: datetime = NOW) -> mesh_pb2.MeshPacket:
    """The matching reply, with the reception facts of a radio that heard it over LoRa."""
    packet = reply_packet()
    packet.rx_time = int(at.timestamp())
    packet.rx_rssi = -70
    packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_LORA
    return packet


def receive(
    dispatcher: CommandDispatcher, radio: RadioSession, packet: mesh_pb2.MeshPacket, at: datetime
) -> None:
    """Take one frame through the real session classification, as the collector does."""
    raw = mesh_pb2.FromRadio(packet=packet).SerializeToString()
    observations = radio.consume(raw, at)
    assert all(value.ingest_class == "device_cache" for value in observations)
    dispatcher.observe(raw, observations, at)


@pytest.mark.parametrize("delivery", ["during", "after"])
def test_a_probe_does_not_discard_the_reply_to_a_command_in_flight(delivery: str) -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        radio = session()
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )

        def probe_and_reply() -> None:
            radio.probe()
            if delivery == "during":
                receive(dispatcher, radio, heard_reply(), NOW)
                loop.call_later(0.05, verify, radio, 43, after(2))
            else:
                verify(radio, 43, after(2))
                receive(dispatcher, radio, heard_reply(after(1)), after(3))

        def stop_after_record() -> None:
            loop.call_soon_threadsafe(stop.set)

        writer.after_write = probe_and_reply
        repository.on_record = stop_after_record
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert repository.command.state is CommandState.COMPLETED
        assert len(writer.payloads) == 1

    asyncio.run(check())


def test_a_probe_keeps_broker_and_local_routing_evidence_and_blocks_new_sends() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        radio = session()
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        # The radio reports its own refusal without any reception metrics.
        refusal = reply_packet(portnums_pb2.ROUTING_APP)
        setattr(refusal, "from", int(RADIO_ID[1:], 16))
        refusal.decoded.payload = mesh_pb2.Routing(
            error_reason=mesh_pb2.Routing.RATE_LIMIT_EXCEEDED
        ).SerializeToString()

        def probe_and_refuse() -> None:
            radio.probe()
            dispatcher.broker_ack(PACKET, int(RADIO_ID[1:], 16), int(TARGET_ID[1:], 16))
            receive(dispatcher, radio, refusal, NOW)

        def stop_when_ended() -> None:
            if repository.command.terminal:
                loop.call_soon_threadsafe(stop.set)

        writer.after_write = probe_and_refuse
        repository.on_record = stop_when_ended
        running = asyncio.create_task(dispatcher.run(writer, stop))
        await asyncio.sleep(0.1)
        assert radio.pending_probe and len(repository.claims) == 1
        verify(radio, 43, NOW)
        await asyncio.wait_for(running, timeout=5)
        command = repository.command
        assert [item.kind for item in command.evidence] == [
            EvidenceKind.BROKER_ACK,
            EvidenceKind.ROUTING_ERROR,
        ]
        assert command.evidence[-1].authenticity == "unverified"
        assert command.state is CommandState.REJECTED and command.rate_limited
        assert len(writer.payloads) == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    "change",
    [None, "sender", "request", "no_reception", "before_dispatch", "late", "generation", "failed"],
)
def test_evidence_during_a_probe_belongs_to_exactly_one_dispatched_request(
    change: str | None,
) -> None:
    radio, at = session(), after(6)
    radio.probe()
    command = sent(request(operation=Operation.REQUEST_POSITION))
    assert command.dispatch is not None
    packet, owner = heard_reply(after(6)), command.request.radio
    if change == "sender":
        setattr(packet, "from", int(TARGET_ID[1:], 16) + 1)
    elif change == "request":
        packet.decoded.request_id = PACKET + 1
    elif change == "no_reception":
        packet.ClearField("rx_rssi")
    elif change == "before_dispatch":
        packet.rx_time = int(after(3).timestamp())
        command = replace(command, dispatch=replace(command.dispatch, at=after(5)))
    elif change == "late":
        at = after(60)
        packet.rx_time = int(at.timestamp())
    elif change == "generation":
        owner = replace(owner, generation=GENERATION + 1)
    elif change == "failed":
        radio.ready = False
    raw = mesh_pb2.FromRadio(packet=packet).SerializeToString()
    evidence = received_evidence(raw, (), at, radio=owner, session=radio, active={PACKET: command})
    assert (evidence is not None) == (change is None)
    if evidence is not None:
        assert evidence.kind is EvidenceKind.REPLY
        assert evidence.authenticity != "public_key_verified"
        assert record_evidence(command, evidence).command.state is CommandState.COMPLETED


class LostClaimRepository(Repository):
    """The second claim commits, but its caller never receives the result."""

    def __init__(self, events: list[str]) -> None:
        super().__init__(events)
        other = sent(request(id="command-2", operation=Operation.REQUEST_POSITION))
        assert other.dispatch is not None
        self.orphan = replace(other, dispatch=replace(other.dispatch, packet_id=PACKET + 1))
        self.orphaned = False
        self.on_orphan_settled: Callable[[], None] = lambda: None

    def claim_next(
        self,
        radio: CommandRadio,
        epoch: str,
        *,
        channels: frozenset[int],
        mqtt_channels: frozenset[int],
        held: frozenset[str] = frozenset(),
    ) -> Command | None:
        claimed = super().claim_next(radio, epoch, channels=channels, mqtt_channels=mqtt_channels)
        if claimed is None and not self.orphaned:
            self.orphaned = True
            raise SQLAlchemyError("Synthetic lost commit response")
        return claimed

    def settle_lost(
        self, radio: CommandRadio, epoch: str, *, cutoff: datetime, active: frozenset[int]
    ) -> int:
        changed = super().settle_lost(radio, epoch, cutoff=cutoff, active=active)
        if self.orphaned and not self.orphan.terminal:
            self.orphan = settled(self.orphan, radio, cutoff, active)
            if self.orphan.terminal:
                self.on_orphan_settled()
        return changed


def test_a_lost_claim_is_reconciled_while_the_session_and_its_requests_continue() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        repository, writer = LostClaimRepository(events), Writer(events)
        loop = asyncio.get_running_loop()
        seen: list[CommandState] = []

        def reconciled() -> None:
            # Look now, because the end of the session also settles the active request.
            seen.extend((repository.orphan.state, repository.command.state))
            loop.call_soon_threadsafe(stop.set)

        repository.on_orphan_settled = reconciled
        dispatcher = CommandDispatcher(
            repository, source(), session(), lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert seen == [CommandState.OUTCOME_UNKNOWN, CommandState.DISPATCHED]
        assert len(writer.payloads) == 1

    asyncio.run(check())


@pytest.mark.parametrize("settlement_fails", [False, True])
def test_a_channel_that_disappears_during_the_claim_is_unknown_without_a_write(
    settlement_fails: bool,
) -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        radio = session()
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        ends: list[CommandState] = []

        def replace_channels() -> None:
            radio.command_channels.add(1)
            radio.command_channels.discard(0)

        def fail() -> None:
            if settlement_fails:
                raise SQLAlchemyError("Synthetic outage")

        def stop_when_ended() -> None:
            if repository.claimed and repository.command.terminal:
                ends.append(repository.command.state)
                loop.call_soon_threadsafe(stop.set)

        repository.after_claim = replace_channels
        repository.before_fail = fail
        repository.after_settle = stop_when_ended
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert ends[0] is CommandState.OUTCOME_UNKNOWN and writer.payloads == []
        assert ("unknown" in events) != settlement_fails

    asyncio.run(check())


def test_a_channel_slot_reassigned_during_a_claim_cannot_send_the_old_message() -> None:
    async def check() -> None:
        events: list[str] = []
        stop = asyncio.Event()
        radio = session()
        repository, writer = Repository(events), Writer(events)
        loop = asyncio.get_running_loop()
        value = request(
            operation=Operation.CHANNEL_TEXT,
            target=target(native_id=BROADCAST_ID, broadcast=True),
            message=ChannelMessage(None, "Fictional message", channel_name="Original"),
        )
        repository.command, _ = send(queued(value), pacing=pacing(target_id=BROADCAST_ID))

        def change_channel(name: str) -> None:
            frame = mesh_pb2.FromRadio(channel={"index": 0, "role": 1, "settings": {"name": name}})
            radio.consume(frame.SerializeToString(), NOW)

        change_channel("Original")
        repository.after_claim = lambda: change_channel("Replacement")

        def stop_when_ended() -> None:
            if repository.claimed and repository.command.terminal:
                loop.call_soon_threadsafe(stop.set)

        repository.after_settle = stop_when_ended
        dispatcher = CommandDispatcher(
            repository, source(), radio, lambda: True, poll_seconds=0.01, clock=lambda: NOW
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        assert writer.payloads == []
        assert "unknown" in events

    asyncio.run(check())


def mqtt_session() -> RadioSession:
    """A verified radio that needs its client proxy for the MQTT path of channel 0."""
    radio = RadioSession(RADIO_ID, nonce_factory=lambda: 42, retain_mqtt=True)
    radio.start()
    mqtt = module_config_pb2.ModuleConfig.MQTTConfig(
        enabled=True, encryption_enabled=True, proxy_to_client_enabled=True
    )
    lora = config_pb2.Config.LoRaConfig(hop_limit=3, tx_enabled=True)
    settings = {"name": "Fictional", "uplink_enabled": True, "downlink_enabled": True}
    for value in (
        mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=int(RADIO_ID[1:], 16))),
        mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")),
        mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)),
        mesh_pb2.FromRadio(moduleConfig=module_config_pb2.ModuleConfig(mqtt=mqtt)),
        mesh_pb2.FromRadio(channel={"index": 0, "role": 1, "settings": settings}),
        mesh_pb2.FromRadio(config_complete_id=42),
    ):
        radio.consume(value.SerializeToString(), NOW)
    return radio


def test_the_configured_mqtt_selection_does_not_depend_on_the_present_proxy() -> None:
    async def check() -> None:
        stop = asyncio.Event()
        events: list[str] = []
        connected = False
        repository, writer = Repository(events), Writer(events)
        repository.claimed = True
        loop = asyncio.get_running_loop()

        def connect_then_stop() -> None:
            nonlocal connected
            if connected:
                loop.call_soon_threadsafe(stop.set)
            connected = True

        repository.before_claim = connect_then_stop
        configured = source()
        assert isinstance(configured.settings, DirectSettings)
        dispatcher = CommandDispatcher(
            repository,
            replace(configured, settings=replace(configured.settings, mqtt_command_radio=True)),
            mqtt_session(),
            lambda: True,
            poll_seconds=0.01,
            clock=lambda: NOW,
            mqtt_connected=lambda: connected,
        )
        await asyncio.wait_for(dispatcher.run(writer, stop), timeout=5)
        ordinary = frozenset({0})
        assert repository.claims[:2] == [
            Claim(True, ordinary, frozenset()),
            Claim(True, ordinary, ordinary),
        ]

    asyncio.run(check())
