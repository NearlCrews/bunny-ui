"""The durable command queue against PostgreSQL. Every node, network, and source is fictional."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from bunnyui.domain.command_routing import (
    CommandError,
    CommandRadio,
    CommandRequest,
    CommandTarget,
    Operation,
)
from bunnyui.domain.command_views import CommandControl
from bunnyui.domain.commands import Command, CommandEvidence, CommandState, EvidenceKind
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import MqttSettings, SourceError, mesh_node_id, node_number
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.command_tables import (
    CommandControlRow,
    CommandRadioPacingRow,
    CommandRow,
    CommandTargetPacingRow,
)
from bunnyui.storage.commands import DUTY_CYCLE_HOLD, MAX_PENDING, PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from sqlalchemy import delete, select

pytestmark = pytest.mark.integration

START = datetime(2026, 12, 24, 12, tzinfo=UTC)
ACTOR = "session:fictional-owner"
NETWORK = "fictional-mesh"
RADIO_NODE = "!0a000001"
OTHER_NODE = "!0a000002"
TARGET_NODE = "!0b000001"
SECOND_TARGET = "!0b000002"
GATEWAY_NODE = "!0c000001"
SOURCE = "fictional-radio"
# A second source row that names the same physical radio as SOURCE.
ALIAS = "fictional-radio-alias"
OTHER_SOURCE = "fictional-other-radio"
BROKER = "fictional-broker"
CHANNELS = frozenset({0})


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now += timedelta(seconds=seconds)
        return self.now


@dataclass
class Bench:
    database: Database
    clock: Clock
    repository: PostgresCommandRepository
    epoch: str

    def radio(
        self,
        source_id: str = SOURCE,
        node: str = RADIO_NODE,
        *,
        generation: int = 1,
        hops: int = 3,
        selected: bool = False,
    ) -> CommandRadio:
        return CommandRadio(
            source_id, NETWORK, Protocol.MESHTASTIC, node, generation, hops, selected
        )

    def request(
        self,
        operation: Operation = Operation.REQUEST_NODE_INFO,
        *,
        radio: CommandRadio | None = None,
        target: str = TARGET_NODE,
        mqtt_only: bool = False,
        ttl: float = 3600,
        hop_limit: int | None = None,
        observers: tuple[str, ...] = (),
    ) -> CommandRequest:
        return CommandRequest(
            id="command-" + uuid4().hex,
            operation=operation,
            radio=radio or self.radio(),
            target=CommandTarget(NETWORK, Protocol.MESHTASTIC, target, mqtt_only),
            created_at=self.clock.now,
            expires_at=self.clock.now + timedelta(seconds=ttl),
            hop_limit=hop_limit,
            observer_source_ids=observers,
        )

    def submit(self, request: CommandRequest, key: str | None = None) -> Command:
        return self.repository.submit(request, ACTOR, key or uuid4().hex, self.epoch)

    def claim(
        self,
        radio: CommandRadio | None = None,
        *,
        channels: frozenset[int] = CHANNELS,
        mqtt_channels: frozenset[int] = CHANNELS,
    ) -> Command | None:
        return self.repository.claim_next(
            radio or self.radio(), self.epoch, channels=channels, mqtt_channels=mqtt_channels
        )

    def settle(
        self,
        *active: Command,
        radio: CommandRadio | None = None,
        cutoff: datetime | None = None,
        epoch: str | None = None,
    ) -> int:
        """Settle as the owner that tracks the `active` commands and has no queued evidence."""
        return self.repository.settle_lost(
            radio or self.radio(),
            epoch or self.epoch,
            cutoff=cutoff or self.clock.now,
            active=frozenset(
                command.dispatch.packet_id for command in active if command.dispatch is not None
            ),
        )

    def report(self, state: str = "connected", source_id: str = SOURCE) -> None:
        """Store what the projector keeps from the present session's latest health report."""
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, source_id)
            assert row is not None
            session.merge(
                SourceHealthRow(
                    id=source_id,
                    generation=row.generation,
                    payload={"state": state},
                    occurred_at=self.clock.now,
                )
            )

    def dispatched(self, request: CommandRequest) -> Command:
        """Submit and claim one command, and require that it is the one dispatched."""
        self.submit(request)
        claimed = self.claim(request.radio)
        assert claimed is not None
        assert claimed.request.id == request.id
        return claimed

    def evidence(self, command: Command, kind: EvidenceKind) -> CommandEvidence:
        """Describe a matching packet from the target. Tests replace what must not match."""
        assert command.dispatch is not None
        radio, target = command.request.radio, command.request.target
        outgoing = kind in {
            EvidenceKind.BROKER_ACK,
            EvidenceKind.BROKER_COPY,
            EvidenceKind.TRANSMIT_REPORT,
        }
        origin, destination = radio.physical_id, target.native_id
        if not outgoing:
            origin, destination = destination, origin
        return CommandEvidence(
            kind=kind,
            source_id=radio.source_id,
            generation=command.dispatch.generation,
            network_id=radio.network_id,
            request_packet_id=command.dispatch.packet_id,
            origin_id=origin,
            destination_id=destination,
            observed_at=self.clock.now,
            ingest_class="live",
            gateway_id=GATEWAY_NODE if kind is EvidenceKind.BROKER_COPY else None,
            packet_type="nodeinfo" if kind is EvidenceKind.REPLY else None,
            payload_decoded=kind is EvidenceKind.REPLY,
            error_code="no_route" if kind is EvidenceKind.ROUTING_ERROR else None,
        )

    def record(self, command: Command, evidence: CommandEvidence) -> Command:
        return self.repository.add_evidence(command.request.id, evidence, self.epoch)

    def state(self, command: Command) -> CommandState:
        return self.repository.get(command.request.id).state

    def replace_session(self, source_id: str = SOURCE) -> None:
        """Start another generation, as the supervisor does after a process exits."""
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, source_id)
            assert row is not None
            row.generation += 1
            session.merge(
                SourceGenerationRow(
                    source_id=source_id,
                    generation=row.generation,
                    network_id=row.network_id,
                    revision=row.revision,
                    started_at=self.clock.now,
                )
            )

    def configure(self, source_id: str = SOURCE, **settings: object) -> None:
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, source_id)
            assert row is not None
            row.settings = {**row.settings, **settings}

    def restore(self, *, paused: bool) -> None:
        """Replace the epoch, as a restore does, and optionally resume for the test."""
        with self.database.session() as session:
            state = session.get(RuntimeState, 1)
            assert state is not None
            state.epoch, state.transmissions_paused = uuid4(), paused
            self.epoch = str(state.epoch)


def _direct_source(source_id: str, node: str) -> SourceConfigurationRow:
    settings = DirectSettings(
        "Fictional radio", NETWORK, "tcp", "fictional-radio.invalid", node, enabled=True
    )
    return SourceConfigurationRow(
        id=source_id,
        kind="direct",
        network_id=NETWORK,
        revision=1,
        generation=1,
        client_id="client-" + source_id,
        settings=asdict(settings),
    )


def _broker_source() -> SourceConfigurationRow:
    settings = MqttSettings(
        "Fictional broker", NETWORK, "broker.invalid", ("fictional/#",), enabled=True
    )
    return SourceConfigurationRow(
        id=BROKER,
        kind="mqtt",
        network_id=NETWORK,
        revision=1,
        generation=1,
        client_id="client-" + BROKER,
        settings=asdict(settings),
    )


@pytest.fixture
def bench(database: Database) -> Bench:
    """Seed one fictional network, whether or not the shared database is new for this test."""
    with database.session() as session:
        for table in (
            CommandRow,
            CommandRadioPacingRow,
            CommandTargetPacingRow,
            CommandControlRow,
            SourceHealthRow,
        ):
            session.execute(delete(table))
        session.merge(NetworkRow(id=NETWORK, name="Fictional mesh", protocol="meshtastic"))
        session.flush()
        for row in (
            _direct_source(SOURCE, RADIO_NODE),
            _direct_source(ALIAS, RADIO_NODE),
            _direct_source(OTHER_SOURCE, OTHER_NODE),
            _broker_source(),
        ):
            session.merge(row)
            session.merge(
                SourceGenerationRow(
                    source_id=row.id,
                    generation=row.generation,
                    network_id=row.network_id,
                    revision=row.revision,
                    started_at=START,
                )
            )
        for native_id in (TARGET_NODE, SECOND_TARGET):
            number = node_number(native_id)
            session.merge(
                NodeIdentityRow(
                    id=mesh_node_id(NETWORK, number),
                    network_id=NETWORK,
                    protocol="meshtastic",
                    native_id=number,
                    identity_state="unverified",
                    notes=[],
                    metrics=[],
                )
            )
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.transmissions_paused = state.fixture_mode = False
        epoch = str(state.epoch)
    clock = Clock()
    return Bench(database, clock, PostgresCommandRepository(database, clock), epoch)


def _together[Result](*calls: Callable[[], Result]) -> list[Result]:
    """Run the calls at the same moment, and raise the first failure."""
    barrier = Barrier(len(calls))

    def run(call: Callable[[], Result]) -> Result:
        barrier.wait(timeout=10)
        return call()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


# Submission and retries


def test_exact_retry_returns_the_original_after_the_source_changed(bench: Bench) -> None:
    key = uuid4().hex
    original = bench.submit(bench.request(), key)
    bench.replace_session()
    bench.configure(enabled=False)
    bench.clock.advance(5)

    # The service proposes another ID, time, and generation when a caller tries again.
    retried = bench.submit(bench.request(radio=bench.radio(generation=2)), key)

    assert retried == original
    assert original.state is CommandState.QUEUED
    assert len(bench.repository.page().commands) == 1


def test_retry_of_a_dispatched_command_does_not_queue_it_again(bench: Bench) -> None:
    key = uuid4().hex
    bench.submit(bench.request(), key)
    claimed = bench.claim()
    bench.clock.advance(20)

    assert bench.submit(bench.request(), key) == claimed
    assert bench.claim() is None


def test_retry_is_recognized_after_shared_request_retention(bench: Bench) -> None:
    key = uuid4().hex
    original = bench.submit(bench.request(), key)
    bench.clock.advance(25 * 3600)

    assert bench.submit(bench.request(), key).request.id == original.request.id
    with pytest.raises(SourceError, match="idempotency_conflict"):
        bench.submit(bench.request(target=SECOND_TARGET), key)


def test_changed_intent_under_the_same_key_conflicts(bench: Bench) -> None:
    key = uuid4().hex
    bench.submit(bench.request(), key)
    changed = (
        bench.request(Operation.TRACEROUTE),
        bench.request(target=SECOND_TARGET),
        bench.request(ttl=60),
        bench.request(hop_limit=1),
        replace(bench.request(), channel_index=1),
        replace(bench.request(), response_timeout_seconds=30),
        bench.request(radio=bench.radio(OTHER_SOURCE, OTHER_NODE)),
    )
    for request in changed:
        with pytest.raises(SourceError, match="idempotency_conflict"):
            bench.submit(request, key)
    # Another caller has its own keys.
    other = bench.repository.submit(bench.request(), "credential:fictional", key, bench.epoch)
    assert other.state is CommandState.QUEUED


def test_concurrent_retries_create_one_command(bench: Bench) -> None:
    key = uuid4().hex
    first, second = bench.request(), bench.request()

    results = _together(lambda: bench.submit(first, key), lambda: bench.submit(second, key))

    assert results[0] == results[1]
    assert len(bench.repository.page().commands) == 1


def test_submission_requires_the_configured_physical_radio(bench: Bench) -> None:
    refused = {
        "radio_identity_mismatch": bench.request(radio=bench.radio(SOURCE, OTHER_NODE)),
        "source_not_command_radio": bench.request(radio=bench.radio(BROKER)),
        "source_not_found": bench.request(radio=bench.radio("fictional-missing")),
        "source_ownership_lost": bench.request(radio=bench.radio(generation=2)),
        "command_target_not_found": bench.request(target="!0b0000ff"),
        "invalid_observer_source": bench.request(observers=(OTHER_SOURCE,)),
    }
    for code, request in refused.items():
        with pytest.raises(CommandError, match=code):
            bench.submit(request)
    bench.configure(enabled=False)
    with pytest.raises(CommandError, match="source_disabled"):
        bench.submit(bench.request())
    assert bench.repository.page().commands == ()


def test_fixture_data_never_transmits(bench: Bench) -> None:
    bench.submit(bench.request())
    with bench.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True

    with pytest.raises(CommandError, match="fixture_source_active"):
        bench.submit(bench.request())
    assert bench.claim() is None


def test_pending_commands_are_bounded_for_each_physical_radio(bench: Bench) -> None:
    for _ in range(MAX_PENDING):
        bench.submit(bench.request(ttl=60))
    with pytest.raises(CommandError, match="command_queue_full"):
        bench.submit(bench.request(radio=bench.radio(ALIAS)))
    bench.submit(bench.request(radio=bench.radio(OTHER_SOURCE, OTHER_NODE)))

    # Expired commands no longer wait, so they do not hold the queue.
    bench.clock.advance(60)
    assert bench.submit(bench.request()).state is CommandState.QUEUED


# Dispatch and pacing


def test_a_claim_is_durable_and_unique_before_it_returns(bench: Bench) -> None:
    claimed = bench.dispatched(bench.request(hop_limit=2))

    assert claimed.state is CommandState.DISPATCHED
    assert claimed.dispatch is not None
    assert claimed.dispatch.hop_limit == 2
    assert 1 <= claimed.dispatch.packet_id <= 0xFFFFFFFF
    assert bench.repository.get(claimed.request.id) == claimed


def test_concurrent_claims_send_one_command(bench: Bench) -> None:
    first = bench.submit(bench.request())
    second = bench.submit(bench.request(target=SECOND_TARGET))

    results = _together(bench.claim, bench.claim)

    claimed = [command for command in results if command is not None]
    assert [command.request.id for command in claimed] == [first.request.id]
    waiting = bench.repository.get(second.request.id)
    assert waiting.state is CommandState.QUEUED
    assert waiting.earliest_send_at == START + timedelta(seconds=10)


def test_concurrent_aliases_share_the_pacing_of_one_radio(bench: Bench) -> None:
    alias = bench.radio(ALIAS)
    bench.submit(bench.request())
    bench.submit(bench.request(radio=alias))

    results = _together(bench.claim, lambda: bench.claim(alias))

    assert sum(command is not None for command in results) == 1
    bench.clock.advance(9)
    assert bench.claim() is None
    assert bench.claim(alias) is None
    bench.clock.advance(1)
    later = [bench.claim(), bench.claim(alias)]
    assert sum(command is not None for command in later) == 1


def test_pacing_survives_a_replacement_session(bench: Bench) -> None:
    bench.dispatched(bench.request(Operation.TRACEROUTE))
    waiting = bench.submit(bench.request(Operation.TRACEROUTE, target=SECOND_TARGET))
    assert waiting.earliest_send_at == START + timedelta(seconds=30)
    bench.replace_session()
    replacement = bench.radio(generation=2)

    bench.clock.advance(29)
    assert bench.claim(replacement) is None
    bench.clock.advance(1)
    claimed = bench.claim(replacement)

    assert claimed is not None
    assert claimed.request.radio.generation == 1
    assert claimed.dispatch is not None
    assert claimed.dispatch.generation == 2


def test_neighbor_limit_applies_to_a_target_across_radios(bench: Bench) -> None:
    other = bench.radio(OTHER_SOURCE, OTHER_NODE)
    bench.submit(bench.request(Operation.REQUEST_NEIGHBOR_INFO))
    bench.submit(bench.request(Operation.REQUEST_NEIGHBOR_INFO, radio=other))

    results = _together(bench.claim, lambda: bench.claim(other))

    assert sum(command is not None for command in results) == 1
    waiting = other if results[1] is None else bench.radio()
    bench.clock.advance(179)
    assert bench.claim(waiting) is None
    bench.clock.advance(1)
    assert bench.claim(waiting) is not None


def test_concurrent_radios_lock_shared_targets_without_a_deadlock(bench: Bench) -> None:
    other = bench.radio(OTHER_SOURCE, OTHER_NODE)
    for radio, targets in (
        (bench.radio(), (TARGET_NODE, SECOND_TARGET)),
        (other, (SECOND_TARGET, TARGET_NODE)),
    ):
        for target in targets:
            bench.submit(bench.request(Operation.REQUEST_NEIGHBOR_INFO, radio=radio, target=target))

    results = _together(bench.claim, lambda: bench.claim(other))

    claimed = [command for command in results if command is not None]
    assert len(claimed) == 2
    assert {command.request.target.native_id for command in claimed} == {
        TARGET_NODE,
        SECOND_TARGET,
    }


def test_a_target_limit_does_not_hold_back_another_operation(bench: Bench) -> None:
    bench.dispatched(bench.request(Operation.REQUEST_NEIGHBOR_INFO))
    neighbor = bench.submit(bench.request(Operation.REQUEST_NEIGHBOR_INFO))
    later = bench.submit(bench.request())
    bench.clock.advance(10)

    claimed = bench.claim()

    assert claimed is not None
    assert claimed.request.id == later.request.id
    assert bench.state(neighbor) is CommandState.QUEUED


def test_a_claim_requires_the_present_session(bench: Bench) -> None:
    waiting = bench.submit(bench.request())
    bench.replace_session()

    with pytest.raises(CommandError, match="source_ownership_lost"):
        bench.claim()
    assert bench.state(waiting) is CommandState.QUEUED


def test_a_request_that_the_radio_no_longer_supports_is_rejected(bench: Bench) -> None:
    waiting = bench.submit(bench.request(hop_limit=3))
    assert bench.claim(bench.radio(hops=2)) is None
    refused = bench.repository.get(waiting.request.id)
    assert (refused.state, refused.reason) == (CommandState.REJECTED, "hop_limit_above_configured")

    waiting = bench.submit(bench.request())
    bench.configure(expected_node_id=OTHER_NODE)
    assert bench.claim(bench.radio(SOURCE, OTHER_NODE)) is None
    refused = bench.repository.get(waiting.request.id)
    assert (refused.state, refused.reason) == (CommandState.REJECTED, "different_radio")


def test_a_disabled_channel_is_rejected_before_dispatch_and_pacing(bench: Bench) -> None:
    disabled = bench.submit(replace(bench.request(), channel_index=1))
    assert bench.claim() is None

    refused = bench.repository.get(disabled.request.id)
    assert (refused.state, refused.reason) == (CommandState.REJECTED, "radio_channel_disabled")
    assert refused.dispatch is None
    with bench.database.session() as session:
        pacing = session.get(CommandRadioPacingRow, RADIO_NODE)
        assert pacing is not None and pacing.last_send_at is None
    # The refusal used no airtime, so the next request does not wait for it.
    assert bench.dispatched(bench.request()).state is CommandState.DISPATCHED


def test_an_mqtt_outage_holds_only_mqtt_requests(bench: Bench) -> None:
    bench.configure(mqtt_command_radio=True)
    radio = bench.radio(selected=True)
    held = bench.submit(bench.request(radio=radio, mqtt_only=True))
    ordinary = bench.submit(bench.request(radio=radio, target=SECOND_TARGET))
    outage: frozenset[int] = frozenset()

    claimed = bench.claim(radio, mqtt_channels=outage)

    assert claimed is not None and claimed.request.id == ordinary.request.id
    assert bench.state(held) is CommandState.QUEUED
    bench.clock.advance(10)
    assert bench.claim(radio, mqtt_channels=outage) is None
    assert bench.state(held) is CommandState.QUEUED
    # The path returns, and the request leaves once.
    restored = bench.claim(radio)
    assert restored is not None and restored.request.id == held.request.id
    bench.clock.advance(10)
    assert bench.claim(radio) is None


def test_a_request_expires_while_its_mqtt_path_is_unavailable(bench: Bench) -> None:
    bench.configure(mqtt_command_radio=True)
    radio = bench.radio(selected=True)
    held = bench.submit(bench.request(radio=radio, mqtt_only=True, ttl=30))
    bench.clock.advance(30)
    assert bench.claim(radio, mqtt_channels=frozenset()) is None
    assert bench.state(held) is CommandState.EXPIRED


def test_a_removed_mqtt_selection_rejects_waiting_mqtt_requests(bench: Bench) -> None:
    bench.configure(mqtt_command_radio=True)
    waiting = bench.submit(bench.request(radio=bench.radio(selected=True), mqtt_only=True))
    bench.configure(mqtt_command_radio=False)
    assert bench.claim(mqtt_channels=frozenset()) is None
    refused = bench.repository.get(waiting.request.id)
    assert (refused.state, refused.reason) == (CommandState.REJECTED, "no_command_radio_selected")


# Cancellation, expiry, and lost sessions


def test_only_a_waiting_command_can_be_canceled(bench: Bench) -> None:
    waiting = bench.submit(bench.request())
    key = uuid4().hex
    canceled = bench.repository.cancel(waiting.request.id, ACTOR, key)
    assert canceled.state is CommandState.CANCELED
    assert bench.repository.cancel(waiting.request.id, ACTOR, key) == canceled
    assert bench.claim() is None

    sent = bench.dispatched(bench.request())
    with pytest.raises(CommandError, match="command_already_dispatched"):
        bench.repository.cancel(sent.request.id, ACTOR, uuid4().hex)
    with pytest.raises(SourceError, match="idempotency_conflict"):
        bench.repository.cancel(sent.request.id, ACTOR, key)
    assert bench.state(sent) is CommandState.DISPATCHED


def test_a_canceled_command_is_never_also_dispatched(bench: Bench) -> None:
    waiting = bench.submit(bench.request())

    def cancel() -> Command | None:
        try:
            return bench.repository.cancel(waiting.request.id, ACTOR, uuid4().hex)
        except CommandError as error:
            assert error.code == "command_already_dispatched"
            return None

    canceled, claimed = _together(cancel, bench.claim)

    assert (canceled is None) != (claimed is None)


def test_a_replacement_never_sends_a_lost_dispatch_again(bench: Bench) -> None:
    lost = bench.dispatched(bench.request())
    waiting = bench.submit(bench.request(target=SECOND_TARGET))
    bench.replace_session()
    replacement = bench.radio(generation=2)
    bench.clock.advance(10)

    assert bench.settle(radio=replacement) == 1
    assert bench.settle(radio=replacement) == 0
    assert bench.state(lost) is CommandState.OUTCOME_UNKNOWN
    claimed = bench.claim(replacement)
    assert claimed is not None
    assert claimed.request.id == waiting.request.id
    bench.clock.advance(60)
    assert bench.claim(replacement) is None


def test_a_failed_write_is_unknown_in_the_same_session(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    command_id = sent.request.id
    for radio in (bench.radio(generation=2), bench.radio(ALIAS)):
        with pytest.raises(CommandError, match="source_ownership_lost"):
            bench.repository.fail_dispatch(command_id, radio, bench.epoch)

    failed = bench.repository.fail_dispatch(command_id, bench.radio(), bench.epoch)

    assert failed.state is CommandState.OUTCOME_UNKNOWN
    bench.clock.advance(60)
    assert bench.claim() is None


def test_settling_keeps_finished_commands(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    completed = bench.record(sent, bench.evidence(sent, EvidenceKind.REPLY))
    assert completed.state is CommandState.COMPLETED

    assert bench.repository.fail_dispatch(sent.request.id, bench.radio(), bench.epoch) == completed
    bench.replace_session()
    assert bench.settle(radio=bench.radio(generation=2)) == 0
    assert bench.repository.get(sent.request.id) == completed


def test_a_restore_ends_the_older_queue(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    waiting = bench.submit(bench.request(target=SECOND_TARGET))
    before = bench.epoch
    bench.restore(paused=False)
    bench.clock.advance(20)

    for call in (
        lambda: bench.repository.claim_next(
            bench.radio(), before, channels=CHANNELS, mqtt_channels=CHANNELS
        ),
        lambda: bench.settle(sent, epoch=before),
        lambda: bench.repository.submit(bench.request(), ACTOR, uuid4().hex, before),
    ):
        with pytest.raises(CommandError, match="command_restore_epoch"):
            call()

    # A matching reply cannot revive a dispatch from before the restore.
    assert bench.record(sent, bench.evidence(sent, EvidenceKind.REPLY)) == sent
    assert bench.claim() is None
    refused = bench.repository.get(waiting.request.id)
    assert (refused.state, refused.reason) == (CommandState.REJECTED, "installation_restored")
    # The restored generation can equal the one that dispatched the command.
    assert bench.settle(sent) == 1
    assert bench.state(sent) is CommandState.OUTCOME_UNKNOWN


def test_expiry_and_no_response_are_different_ends(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    waiting = bench.submit(bench.request(ttl=5))
    bench.clock.advance(5)
    assert bench.settle(sent) == 1
    assert bench.state(waiting) is CommandState.EXPIRED
    assert bench.state(sent) is CommandState.DISPATCHED

    bench.clock.advance(55)
    assert bench.settle(sent) == 1
    assert bench.state(sent) is CommandState.NO_RESPONSE


def test_settling_does_not_pass_the_time_of_the_last_recorded_evidence(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    cutoff = bench.clock.advance(59.4)
    bench.clock.advance(0.1)
    reply = bench.evidence(sent, EvidenceKind.REPLY)
    bench.clock.advance(0.6)

    # The owner looked for evidence at the cutoff, and then waited for the database.
    assert bench.settle(sent, cutoff=cutoff) == 0
    assert bench.record(sent, reply).state is CommandState.COMPLETED
    assert bench.settle(sent) == 0


def test_an_untracked_dispatch_is_unknown_and_an_active_one_continues(bench: Bench) -> None:
    active = bench.dispatched(bench.request())
    bench.clock.advance(10)
    # The claim commits, but its result never reaches the owner.
    orphan = bench.dispatched(bench.request(target=SECOND_TARGET))
    bench.clock.advance(2)

    assert bench.settle(active) == 1

    assert bench.state(orphan) is CommandState.OUTCOME_UNKNOWN
    assert bench.state(active) is CommandState.DISPATCHED
    reply = bench.evidence(active, EvidenceKind.REPLY)
    assert bench.record(active, reply).state is CommandState.COMPLETED


# Evidence


def test_a_saved_source_revision_fences_its_previous_live_command_session(bench: Bench) -> None:
    waiting = bench.submit(bench.request())
    with bench.database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.revision += 1
    with pytest.raises(CommandError, match="source_ownership_lost"):
        bench.claim()
    assert bench.state(waiting) is CommandState.QUEUED


def test_a_broker_echo_and_self_acknowledgment_never_complete(bench: Bench) -> None:
    bench.configure(mqtt_command_radio=True)
    radio = bench.radio(selected=True)
    sent = bench.dispatched(bench.request(radio=radio, mqtt_only=True, observers=(BROKER,)))
    acknowledged = replace(
        bench.evidence(sent, EvidenceKind.ROUTING_ACK),
        origin_id=RADIO_NODE,
        destination_id=RADIO_NODE,
    )
    copy = replace(
        bench.evidence(sent, EvidenceKind.BROKER_COPY), source_id=BROKER, gateway_id=RADIO_NODE
    )

    for evidence in (bench.evidence(sent, EvidenceKind.BROKER_ACK), copy, acknowledged):
        assert bench.record(sent, evidence).state is CommandState.BROKER_ACCEPTED
    stored = bench.repository.get(sent.request.id)
    assert len(stored.evidence) == 3
    # Repeats add nothing, so the evidence stays bounded.
    assert bench.record(sent, copy) == stored

    bench.clock.advance(60)
    assert bench.settle(sent, radio=radio) == 1
    assert bench.state(sent) is CommandState.NO_RESPONSE


def test_evidence_must_match_the_exact_dispatch(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    assert sent.dispatch is not None
    reply = bench.evidence(sent, EvidenceKind.REPLY)
    for wrong in (
        replace(reply, request_packet_id=sent.dispatch.packet_id ^ 2 or 1),
        replace(reply, origin_id=SECOND_TARGET),
        replace(reply, packet_type="position"),
        replace(reply, payload_decoded=False),
        replace(reply, ingest_class="snapshot"),
        replace(reply, source_id=OTHER_SOURCE),
    ):
        assert bench.record(sent, wrong) == sent
    # A session that no longer owns its source cannot report anything.
    with pytest.raises(CommandError, match="source_ownership_lost"):
        bench.record(sent, replace(reply, generation=2))
    assert bench.repository.get(sent.request.id) == sent


def test_a_matching_reply_completes_and_is_final(bench: Bench) -> None:
    sent = bench.dispatched(bench.request())
    bench.clock.advance(3)
    completed = bench.record(sent, bench.evidence(sent, EvidenceKind.REPLY))

    assert completed.state is CommandState.COMPLETED
    assert bench.repository.get(sent.request.id) == completed
    assert bench.record(sent, bench.evidence(sent, EvidenceKind.ROUTING_ERROR)) == completed


@pytest.mark.parametrize(
    ("error_code", "wait"),
    [
        ("rate_limit_exceeded", timedelta(seconds=10)),
        ("duty_cycle_limit", DUTY_CYCLE_HOLD),
    ],
)
def test_a_rate_refusal_restarts_the_pacing(bench: Bench, error_code: str, wait: timedelta) -> None:
    sent = bench.dispatched(bench.request())
    waiting = bench.submit(bench.request(target=SECOND_TARGET))
    refused_at = bench.clock.advance(8)
    error = replace(bench.evidence(sent, EvidenceKind.ROUTING_ERROR), error_code=error_code)

    refused = bench.record(sent, error)

    assert (refused.state, refused.reason) == (CommandState.REJECTED, error_code)
    bench.clock.advance(wait.total_seconds() - 1)
    assert bench.claim() is None
    assert bench.repository.get(waiting.request.id).earliest_send_at == refused_at + wait
    bench.clock.advance(1)
    claimed = bench.claim()
    assert claimed is not None
    assert claimed.request.id == waiting.request.id


# Control, pages, and audit


def test_the_pause_is_revisioned_and_stops_dispatch(bench: Bench) -> None:
    waiting = bench.submit(bench.request())
    assert bench.repository.control() == CommandControl(False, 0, bench.epoch)
    key = uuid4().hex

    paused = bench.repository.set_paused(True, 0, ACTOR, key, bench.epoch)

    assert paused == bench.repository.control() == CommandControl(True, 1, bench.epoch)
    assert bench.repository.set_paused(True, 0, ACTOR, key, bench.epoch) == paused
    with pytest.raises(CommandError, match="revision_conflict"):
        bench.repository.set_paused(False, 0, ACTOR, uuid4().hex, bench.epoch)
    with pytest.raises(CommandError, match="transmissions_paused"):
        bench.submit(bench.request())
    assert bench.claim() is None
    assert bench.state(waiting) is CommandState.QUEUED

    assert bench.repository.set_paused(False, 1, ACTOR, uuid4().hex, bench.epoch) == CommandControl(
        False, 2, bench.epoch
    )
    assert bench.claim() is not None


def test_a_restore_invalidates_the_earlier_pause_revision(bench: Bench) -> None:
    resumed = bench.repository.set_paused(False, 0, ACTOR, uuid4().hex, bench.epoch)
    bench.restore(paused=True)

    current = bench.repository.control()

    assert current == CommandControl(True, resumed.revision + 1, bench.epoch)
    with pytest.raises(CommandError, match="revision_conflict"):
        bench.repository.set_paused(False, resumed.revision, ACTOR, uuid4().hex, bench.epoch)
    after = bench.repository.set_paused(False, current.revision, ACTOR, uuid4().hex, bench.epoch)
    assert (
        after
        == bench.repository.control()
        == CommandControl(False, current.revision + 1, bench.epoch)
    )


def test_restore_epoch_rejects_an_old_pause_intent_even_when_revision_matches(bench: Bench) -> None:
    before = bench.repository.control()
    bench.restore(paused=True)
    assert bench.repository.control().revision == before.revision
    with pytest.raises(CommandError, match="command_restore_epoch"):
        bench.repository.set_paused(False, before.revision, ACTOR, uuid4().hex, before.epoch)
    assert bench.repository.control().paused


def test_maintenance_expires_work_without_a_returning_source(bench: Bench) -> None:
    pending = bench.submit(bench.request(ttl=30))
    bench.clock.advance(31)
    assert bench.repository.sweep() == 1
    assert bench.state(pending) is CommandState.EXPIRED


def test_maintenance_settles_a_disabled_sources_dispatch_as_unknown(bench: Bench) -> None:
    command = bench.dispatched(bench.request())
    bench.configure(enabled=False)
    assert bench.repository.sweep() == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_maintenance_observes_response_deadlines_without_claiming_link_failure(
    bench: Bench,
) -> None:
    command = bench.dispatched(bench.request())
    bench.clock.advance(61)
    bench.report()
    # Only the live owner knows whether a reply is still in its memory.
    assert bench.repository.sweep() == 0
    assert bench.state(command) is CommandState.DISPATCHED
    assert bench.settle(command) == 1
    assert bench.state(command) is CommandState.NO_RESPONSE


def test_maintenance_leaves_a_timely_reply_to_the_live_owner(bench: Bench) -> None:
    command = bench.dispatched(bench.request())
    bench.clock.advance(59.5)
    reply = bench.evidence(command, EvidenceKind.REPLY)
    bench.report()
    bench.clock.advance(0.6)

    assert bench.repository.sweep() == 0
    assert bench.record(command, reply).state is CommandState.COMPLETED


def test_maintenance_settles_a_silent_owners_dispatch_as_unknown(bench: Bench) -> None:
    command = bench.dispatched(replace(bench.request(), response_timeout_seconds=120))
    bench.clock.advance(1)
    bench.report()
    bench.clock.advance(90)
    assert bench.repository.sweep() == 0
    # The owner was killed, so its last report still says that it is connected.
    bench.clock.advance(30)
    assert bench.repository.sweep() == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_maintenance_settles_an_owner_that_never_reported_as_unknown(bench: Bench) -> None:
    command = bench.dispatched(bench.request())
    # The first report of a session can arrive after its first dispatch.
    bench.clock.advance(61)
    assert bench.repository.sweep() == 0
    bench.clock.advance(30)
    assert bench.repository.sweep() == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_maintenance_settles_a_superseded_revision_as_unknown(bench: Bench) -> None:
    command = bench.dispatched(bench.request())
    with bench.database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None and source.settings["enabled"]
        source.revision += 1
    bench.clock.advance(61)
    bench.report("connecting")
    assert bench.repository.sweep() == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_maintenance_settles_a_lost_generation_as_unknown(bench: Bench) -> None:
    replaced = bench.dispatched(bench.request())
    bench.replace_session()
    unrecorded = bench.dispatched(
        bench.request(radio=bench.radio(OTHER_SOURCE, OTHER_NODE), target=SECOND_TARGET)
    )
    with bench.database.session() as session:
        session.execute(
            delete(SourceGenerationRow).where(SourceGenerationRow.source_id == OTHER_SOURCE)
        )
    bench.report()
    bench.report(source_id=OTHER_SOURCE)
    assert bench.repository.sweep() == 2
    for command in (replaced, unrecorded):
        assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


@pytest.mark.parametrize("state", ["connecting", "stopped", "upstream_unavailable", "contended"])
def test_maintenance_trusts_an_inactive_report_only_after_the_dispatch(
    bench: Bench, state: str
) -> None:
    bench.report(state)
    bench.clock.advance(2)
    command = bench.dispatched(bench.request())
    bench.clock.advance(1)
    assert bench.repository.sweep() == 0
    bench.report(state)
    assert bench.repository.sweep() == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_live_dispatches_do_not_starve_other_maintenance(bench: Bench) -> None:
    live = bench.dispatched(bench.request())
    expired = bench.submit(bench.request(target=SECOND_TARGET, ttl=30))
    bench.clock.advance(61)
    bench.report()
    assert bench.repository.sweep(limit=1) == 1
    assert bench.state(expired) is CommandState.EXPIRED
    assert bench.state(live) is CommandState.DISPATCHED


def test_due_work_is_not_starved_by_older_waiting_requests(bench: Bench) -> None:
    future = bench.submit(bench.request(target=SECOND_TARGET, ttl=3600))
    with bench.database.session() as session:
        postponed = session.get(CommandRow, future.request.id)
        assert postponed is not None
        postponed.earliest_send_at = bench.clock.now + timedelta(seconds=600)
    due = bench.dispatched(bench.request())
    # Its owner never reported again, so maintenance is responsible for it.
    bench.clock.advance(91)
    assert bench.repository.sweep(limit=1) == 1
    assert bench.state(due) is CommandState.OUTCOME_UNKNOWN
    assert bench.state(future) is CommandState.QUEUED


def test_maintenance_preserves_terminal_results_and_retires_only_old_metadata(bench: Bench) -> None:
    old = bench.submit(bench.request(ttl=30))
    bench.repository.cancel(old.request.id, ACTOR, uuid4().hex)
    bench.clock.advance(91 * 86400)
    current = bench.submit(bench.request())
    assert bench.repository.sweep() == 1
    with pytest.raises(CommandError, match="command_not_found"):
        bench.repository.get(old.request.id)
    assert bench.state(current) is CommandState.QUEUED


def test_late_session_shutdown_cannot_change_a_successor_dispatch(bench: Bench) -> None:
    old = bench.radio()
    bench.replace_session()
    current = bench.radio(generation=2)
    command = bench.dispatched(bench.request(radio=current))
    assert bench.repository.end_session(old, bench.epoch) == 0
    assert bench.state(command) is CommandState.DISPATCHED
    assert bench.repository.end_session(current, bench.epoch) == 1
    assert bench.state(command) is CommandState.OUTCOME_UNKNOWN


def test_pages_are_bounded_and_complete(bench: Bench) -> None:
    submitted = [bench.submit(bench.request()).request.id for _ in range(5)]
    other = bench.submit(bench.request(radio=bench.radio(OTHER_SOURCE, OTHER_NODE)))

    listed: list[str] = []
    after: str | None = None
    for size in (2, 2, 1):
        page = bench.repository.page(SOURCE, after, 2)
        assert len(page.commands) == size
        listed.extend(command.request.id for command in page.commands)
        after = page.next_after
    assert after is None
    assert listed == submitted[::-1]
    assert bench.repository.page(limit=1).commands == (other,)

    for limit in (0, 101):
        with pytest.raises(CommandError, match="invalid_page_limit"):
            bench.repository.page(limit=limit)
    with pytest.raises(CommandError, match="invalid_page_cursor"):
        bench.repository.page(after="command-unknown")
    with pytest.raises(CommandError, match="invalid_identifier"):
        bench.repository.page("not a source")
    with pytest.raises(CommandError, match="command_not_found"):
        bench.repository.get("command-unknown")


def test_audit_names_the_action_and_command_only(bench: Bench) -> None:
    key = uuid4().hex
    request = bench.request()
    command_id = bench.submit(request, key).request.id
    bench.submit(request, key)
    bench.repository.cancel(command_id, ACTOR, uuid4().hex)

    with bench.database.session() as session:
        entries = session.scalars(select(AuditRow).where(AuditRow.target_id == command_id)).all()
        recorded = sorted((entry.actor_id, entry.action, entry.result) for entry in entries)
    assert recorded == [
        (ACTOR, "command.cancel", "canceled"),
        (ACTOR, "command.submit", "queued"),
    ]
