"""Run the real ingestion, projector, and rule engine against PostgreSQL, on one test clock.

Every node, network, and source is fictional, and nothing here opens a connection to a radio.
"""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from bunnyui.domain.command_routing import CommandRadio
from bunnyui.domain.commands import Command, CommandState
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NeighborReport,
    NodeClaim,
    ReceivedMessage,
    TelemetryValue,
)
from bunnyui.domain.observations import Protocol
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_views import RuleRun, SettingsChange, StoredRule
from bunnyui.domain.sources import MqttSettings, SourceHealth, mesh_node_id
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.storage import command_routes, ingestion, message_ingestion, rule_signals
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.projector import Projector
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rule_tables import RuleMessageInputRow, RuleRuntimeRow, RuleSignalRow
from bunnyui.storage.rules import PostgresRuleRepository
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.tests.rules.support import rule

ACTOR = "session:fictional-owner"
NETWORK = "network-one"
RADIO_A, RADIO_B = "radio-a", "radio-b"
BROKER = "broker"
RADIO_NODES = {RADIO_A: 0x0A000001, RADIO_B: 0x0A000002}
SENDER = 0x0B000001
SENDER_ID = mesh_node_id(NETWORK, SENDER)
CHANNELS = frozenset({0, 1})


@dataclass
class Clock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now += timedelta(seconds=seconds)
        return self.now


@dataclass
class RuleBench:
    database: Database
    clock: Clock
    projector: Projector
    engine: RuleEngine
    rules: PostgresRuleRepository
    commands: PostgresCommandRepository
    ingestion: PostgresIngestionRepository
    packets: int = field(default=100)

    # State

    def session(self) -> Any:
        return self.database.session()

    def scalar(self, statement: Any) -> Any:
        with self.database.session() as session:
            return session.scalar(statement)

    def edit(self, change: Callable[[Session], object]) -> None:
        with self.database.session() as session:
            change(session)

    def count(self, table: type[Any], *criteria: Any) -> int:
        return self.scalar(select(func.count()).select_from(table).where(*criteria))

    @property
    def epoch(self) -> str:
        return str(self.scalar(select(RuntimeState.epoch)))

    def restore(self, *, paused: bool = True) -> UUID:
        """Replace the epoch, as restoring a backup does."""
        epoch = uuid4()

        def change(session: Session) -> None:
            state = session.get(RuntimeState, 1)
            assert state is not None
            state.epoch, state.transmissions_paused = epoch, paused

        self.edit(change)
        return epoch

    def report(self, *source_ids: str, state: str | None = None, **changes: Any) -> None:
        """Store the health that each source last reported, at the present time."""

        def change(session: Session) -> None:
            for source_id in source_ids or (*RADIO_NODES, BROKER):
                radio = source_id in RADIO_NODES
                health = SourceHealth(
                    state=state or ("connected" if radio else "subscribed"),
                    radio_node_id=f"!{RADIO_NODES[source_id]:08x}" if radio else None,
                    radio_hop_limit=3 if radio else None,
                    radio_tx_enabled=True if radio else None,
                    radio_channel_indices=(0, 1) if radio else (),
                    radio_channel_names={"0": "Fictional", "1": "Second"} if radio else {},
                    radio_modem_preset="LongFast" if radio else None,
                )
                row = session.get(SourceConfigurationRow, source_id)
                assert row is not None
                session.merge(
                    SourceHealthRow(
                        id=source_id,
                        generation=row.generation,
                        payload={**asdict(health), **changes},
                        occurred_at=self.clock.now,
                    )
                )

        self.edit(change)

    def add_broker(self, source_id: str) -> None:
        """Observe the network through one more MQTT source."""
        self.edit(lambda session: _add_source(session, source_id, self.clock.now))
        self.report(source_id)

    def set_node(self, node_id: str, **values: Any) -> None:
        def change(session: Session) -> None:
            row = session.get(NodeProjection, node_id)
            assert row is not None
            for name, value in values.items():
                setattr(row, name, value)

        self.edit(change)

    def set_identity(self, node_id: str, **values: Any) -> None:
        def change(session: Session) -> None:
            row = session.get(NodeIdentityRow, node_id)
            assert row is not None
            for name, value in values.items():
                setattr(row, name, value)

        self.edit(change)

    # Rules

    def enable(self, value: dict[str, Any] | None = None) -> StoredRule:
        created = self.rules.create(
            decode_definition(value or rule()), "custom", ACTOR, str(uuid4())
        )
        return self.rules.enable(created.summary.id, 1, ACTOR, str(uuid4()), checked=True)

    def configure(self, **changes: Any) -> None:
        now = self.rules.settings()
        values: dict[str, Any] = {
            "automation_paused": now.automation_paused,
            "source_budget_ms": now.source_budget_ms,
            "network_budget_ms": now.network_budget_ms,
            **changes,
        }
        self.rules.save_settings(
            SettingsChange(**values), now.revision, ACTOR, str(uuid4()), checked=True
        )

    def runs(self, stored: StoredRule) -> tuple[RuleRun, ...]:
        """Return the runs of a rule from oldest to newest."""
        return self.rules.runs(stored.summary.id, None, 100).runs[::-1]

    def outcomes(self, stored: StoredRule) -> list[tuple[str, str | None]]:
        return [(run.outcome, run.reason) for run in self.runs(stored)]

    # Traffic

    def observe(
        self,
        source_id: str = RADIO_A,
        *,
        sender: int = SENDER,
        packet_id: int | None = None,
        text: str | None = "ping",
        channel_index: int = 0,
        ingest_class: str = "live",
        delayed: bool = False,
        received_at: datetime | None = None,
        receipt_id: str | None = None,
        payload: str | None = None,
        **changes: Any,
    ) -> None:
        """Admit one reception. `payload` stands for the bytes that identify the packet."""
        if packet_id is None:
            self.packets += 1
            packet_id = self.packets
        radio = source_id in RADIO_NODES
        content = payload or f"{sender}:{packet_id}:{text}"
        values: dict[str, Any] = {
            "received_at": received_at or self.clock.now,
            "native_sender": sender,
            "native_destination": 0xFFFFFFFF,
            "packet_id": packet_id,
            "gateway_id": RADIO_NODES.get(source_id, 0x0C000001),
            "channel": "Fictional",
            "packet_type": "text",
            "port": 1,
            "decode_state": "decoded_by_radio" if radio else "decoded_by_gateway",
            "authenticity": "unverified",
            "ingest_class": ingest_class,
            "via_mqtt": False,
            "hop_start": 3,
            "hop_limit": 2,
            "rssi_dbm": -80.0,
            "snr_db": 5.0,
            "fingerprint": content.encode().hex().ljust(64, "0")[:64],
            "fingerprint_kind": "decrypted",
            "connection": "direct" if radio else "mqtt",
            "message": ReceivedMessage(channel_index, text)
            if text is not None and radio and ingest_class == "live"
            else None,
            **changes,
        }
        self.ingestion.append(
            IngestionDelivery(
                source_id,
                1,
                1,
                NETWORK,
                receipt_id or uuid4().hex,
                MeshObservation(**values),
                delayed=delayed,
            )
        )

    def introduce(self, *senders: int, source_id: str = RADIO_A) -> None:
        """Make nodes known through live traffic that is not a message."""
        for sender in senders:
            self.observe(
                source_id,
                sender=sender,
                text=None,
                port=4,
                packet_type="nodeinfo",
                node_claim=NodeClaim(sender, f"Node {sender:x}", "N"),
            )
        self.project()

    def measure(
        self,
        value: float,
        *,
        sender: int = SENDER,
        name: str = "temperature",
        ingest_class: str = "live",
    ) -> None:
        self.observe(
            sender=sender,
            text=None,
            port=67,
            packet_type="telemetry",
            ingest_class=ingest_class,
            telemetry=(TelemetryValue(name, value, "K" if name == "temperature" else "1"),),
        )
        self.project()

    def report_neighbors(self, report: NeighborReport) -> None:
        self.observe(
            sender=report.reporter,
            text=None,
            port=71,
            packet_type="neighborinfo",
            neighbors=report,
        )
        self.project()

    # Work

    def project(self) -> None:
        for _ in range(20):
            if not self.projector.run_once():
                return

    def step(self) -> bool:
        with self.projector.transaction() as session:
            return self.engine.step(session)

    def settle(self, seconds: float = 4) -> None:
        """Project everything, wait for the responder window, and evaluate."""
        self.project()
        self.clock.advance(seconds)
        self.report()
        while self.step():
            pass

    def run_for(self, seconds: int, *, every: int = 30) -> None:
        """Let the engine and the sources work for a while."""
        for _ in range(0, seconds, every):
            self.clock.advance(every)
            self.report()
            self.step()

    # Commands

    def radio(self, source_id: str = RADIO_A) -> CommandRadio:
        return CommandRadio(
            source_id,
            NETWORK,
            Protocol.MESHTASTIC,
            f"!{RADIO_NODES[source_id]:08x}",
            1,
            3,
            False,
        )

    def claim(self, source_id: str = RADIO_A) -> Command | None:
        return self.commands.claim_next(
            self.radio(source_id), self.epoch, channels=CHANNELS, mqtt_channels=frozenset()
        )

    def end_period(self, command: Command, source_id: str = RADIO_A) -> None:
        """End the response period of a dispatched command, as its live session does."""
        assert command.dispatch is not None
        self.clock.advance(command.request.response_timeout_seconds + 1)
        self.report()
        self.commands.settle_lost(
            self.radio(source_id),
            self.epoch,
            cutoff=self.clock.now,
            active=frozenset({command.dispatch.packet_id}),
        )

    def queued(self) -> Sequence[CommandRow]:
        with self.database.session() as session:
            return session.scalars(select(CommandRow).order_by(CommandRow.sequence)).all()

    def states(self) -> list[CommandState]:
        return [CommandState(row.state) for row in self.queued()]

    def signals(self) -> int:
        return self.count(RuleSignalRow)

    def stored_text(self) -> int:
        return self.count(RuleMessageInputRow)

    def runtime(self) -> RuleRuntimeRow:
        with self.database.session() as session:
            row = session.get(RuleRuntimeRow, 1)
            assert row is not None
            return row


def _source(source_id: str) -> SourceConfigurationRow:
    radio = RADIO_NODES.get(source_id)
    if radio is not None:
        settings: DirectSettings | MqttSettings = DirectSettings(
            f"Fictional {source_id}",
            NETWORK,
            "tcp",
            "fictional.invalid",
            f"!{radio:08x}",
            enabled=True,
        )
    else:
        settings = MqttSettings(
            "Fictional broker", NETWORK, "broker.invalid", ("fictional/#",), enabled=True
        )
    return SourceConfigurationRow(
        id=source_id,
        kind="direct" if radio is not None else "mqtt",
        network_id=NETWORK,
        revision=1,
        generation=1,
        client_id=f"client-{source_id}",
        settings=asdict(settings),
    )


def _add_source(session: Session, source_id: str, at: datetime) -> None:
    session.add(_source(source_id))
    session.add(
        SourceGenerationRow(
            source_id=source_id, generation=1, network_id=NETWORK, revision=1, started_at=at
        )
    )


@pytest.fixture
def bench(database: Database, monkeypatch: pytest.MonkeyPatch) -> Iterator[RuleBench]:
    """Create two radios and a broker on one network, with everything on one clock."""
    clock = Clock(datetime.now(UTC).replace(microsecond=0))
    for module in (command_routes, ingestion, message_ingestion, rule_signals):
        monkeypatch.setattr(module, "utc_now", clock)
    with database.session() as session:
        session.add(NetworkRow(id=NETWORK, name="Fictional mesh", protocol="meshtastic"))
        session.flush()
        for source_id in (*RADIO_NODES, BROKER):
            _add_source(session, source_id, clock.now)
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.transmissions_paused = state.fixture_mode = False
    projector = Projector(database)
    assert projector.acquire()
    result = RuleBench(
        database,
        clock,
        projector,
        RuleEngine(Re2Patterns().matches, clock),
        PostgresRuleRepository(database, clock),
        PostgresCommandRepository(database, clock),
        PostgresIngestionRepository(database),
    )
    result.report()
    result.introduce(SENDER)
    result.step()
    try:
        yield result
    finally:
        projector.release()
