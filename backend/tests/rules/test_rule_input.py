"""One logical message causes one run, and nothing that is not new live traffic causes any."""

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import ReceivedMessage
from bunnyui.storage.command_tables import CommandRow, CommandTextRow
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rule_tables import RuleRunRow, RuleSignalRow
from sqlalchemy import select, text, update

from backend.tests.messages.support import store_channel
from backend.tests.rules.bench import (
    ACTOR,
    BROKER,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import PATTERNS, message_rule, policy, rule

pytestmark = pytest.mark.integration
SECOND_BROKER = "broker-two"


@pytest.mark.parametrize("first", range(4))
@pytest.mark.parametrize("step", [1, -1], ids=["forward", "backward"])
def test_one_message_heard_by_every_source_sends_one_tapback(
    bench: RuleBench, first: int, step: int
) -> None:
    bench.add_broker(SECOND_BROKER)
    stored = bench.enable()
    sources = (BROKER, RADIO_B, SECOND_BROKER, RADIO_A)
    for source in (sources[(first + step * index) % 4] for index in range(4)):
        bench.observe(source, packet_id=500, snr_db=9.0 if source == RADIO_B else 1.0)
        bench.project()
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]
    (command,) = bench.queued()
    # The radio that heard the message best answers it.
    assert (command.operation, command.source_id) == ("channel_tapback", RADIO_B)
    run = bench.runs(stored)[0]
    assert {item["source_id"] for item in run.facts["receptions"]} == {RADIO_A, RADIO_B}
    assert bench.signals() == 1 and bench.stored_text() == 0


def test_late_copies_and_repeated_projection_add_nothing(bench: RuleBench) -> None:
    stored = bench.enable()
    receipt: dict[str, Any] = {
        "packet_id": 501,
        "receipt_id": "receipt-one",
        "received_at": bench.clock.now,
    }
    bench.observe(RADIO_A, **receipt)
    bench.settle()

    def project_again(session: Any) -> None:
        kind = CommittedWork.kind == "mqtt.observation"
        session.execute(update(CommittedWork).where(kind).values(processed_at=None))

    # The same receipt, its projection again, and a late copy from another radio.
    bench.clock.advance(30)
    bench.observe(RADIO_A, **receipt)
    bench.edit(project_again)
    bench.settle()
    bench.observe(RADIO_B, packet_id=501)
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]
    assert len(bench.queued()) == 1 and bench.signals() == 1
    assert bench.stored_text() == 0


def test_a_changed_logical_packet_adds_nothing(bench: RuleBench) -> None:
    def logical_ids() -> dict[str, str]:
        with bench.session() as session:
            history = ObservationHistoryRow
            rows = session.execute(
                select(history.receipt_id, history.logical_id).where(history.packet_id == 502)
            )
            return {row.receipt_id: row.logical_id for row in rows}

    stored = bench.enable()
    start = bench.clock.now
    bench.observe(RADIO_A, packet_id=502)
    bench.settle()
    bench.run_for(540, every=60)
    bench.observe(RADIO_B, packet_id=502, payload="different-bytes")
    bench.settle()
    before = logical_ids()
    assert len(before) == 2 and len(set(before.values())) == 1
    # A record from before the first one moves the time window, so the second copy leaves it.
    bench.observe(BROKER, packet_id=502, received_at=start - timedelta(seconds=300))
    bench.settle()
    after = logical_ids()
    assert any(after[receipt] != logical for receipt, logical in before.items())
    assert bench.outcomes(stored) == [("acted", None)]
    assert len(bench.queued()) == 1 and bench.signals() == 1 and bench.stored_text() == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"ingest_class": "retained"},
        {"ingest_class": "device_cache"},
        {"ingest_class": "import"},
        {"delayed": True},
        {"ingest_class": "local_report"},
        {"is_map_report": True},
    ],
    ids=lambda item: "-".join(map(str, item.values())),
)
def test_input_that_is_not_live_creates_no_signal(
    bench: RuleBench, changes: dict[str, Any]
) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, **changes)
    bench.observe(BROKER, **changes)
    bench.settle()
    assert bench.signals() == 0 and bench.stored_text() == 0
    assert bench.runs(stored) == () and not bench.queued()


def test_reconnecting_to_a_full_cache_changes_nothing(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, packet_id=510)
    bench.settle()
    for _ in range(2):
        for packet_id in range(500, 520):
            bench.observe(RADIO_A, packet_id=packet_id, ingest_class="device_cache")
        bench.settle()
    assert len(bench.runs(stored)) == 1 and len(bench.queued()) == 1


def test_a_replayed_packet_outside_the_propagation_window_triggers_nothing(
    bench: RuleBench,
) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, packet_id=520)
    bench.settle()
    bench.clock.advance(3600)
    bench.observe(RADIO_A, packet_id=520)
    bench.observe(RADIO_B, packet_id=520)
    bench.settle()
    assert len(bench.runs(stored)) == 1 and len(bench.queued()) == 1


def test_a_late_anchor_can_invalidate_a_pending_rule_signal(bench: RuleBench) -> None:
    stored = bench.enable()
    at = bench.clock.now
    bench.observe(RADIO_A, packet_id=521)
    bench.project()
    assert bench.count(RuleSignalRow, RuleSignalRow.processed_at.is_(None)) == 1
    bench.observe(RADIO_B, packet_id=521, received_at=at - timedelta(hours=1), delayed=True)
    bench.settle()
    assert bench.count(ObservationHistoryRow, ObservationHistoryRow.possible_replay) == 1
    assert bench.runs(stored) == () and not bench.queued()
    assert bench.stored_text() == 0


def test_owned_radios_and_empty_packet_ids_never_trigger(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, sender=RADIO_NODES[RADIO_B])
    bench.observe(RADIO_A, packet_id=0)
    bench.observe(RADIO_A, text=None)
    # The decoder also supplies the text of these, which only a conversation uses.
    for message in (
        ReceivedMessage(0, "ping", direct=True),
        ReceivedMessage(0, "ping", tapback=True, reply_to=7),
        ReceivedMessage(None, "ping"),
    ):
        bench.observe(RADIO_A, message=message)
    bench.settle()
    assert bench.runs(stored) == () and bench.stored_text() == 0


def test_mqtt_only_messages_need_the_opt_in(bench: RuleBench) -> None:
    strict = bench.enable()
    bench.observe(RADIO_A, via_mqtt=True)
    bench.settle()
    assert bench.outcomes(strict) == [("skipped", "mqtt_only_input")] and not bench.queued()
    open_rule = bench.enable(message_rule(name="Open", allow_mqtt_input=True))
    bench.observe(RADIO_A, via_mqtt=True)
    # A broker observation has no channel number, so its source can never answer.
    bench.observe(BROKER)
    bench.settle()
    assert bench.outcomes(open_rule) == [("acted", None)]
    assert [row.source_id for row in bench.queued()] == [RADIO_A]


def test_a_late_worker_records_a_stale_message_and_does_not_answer(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.project()
    bench.clock.advance(600)
    bench.report()
    bench.step()
    assert bench.outcomes(stored) == [("skipped", "stale_event")] and not bench.queued()


def test_a_notice_rate_limit_counts_acts_even_after_history_is_capped(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.rule_runs.MAX_RUNS_PER_HOUR", 2)
    stored = bench.enable(
        rule(
            actions=[{"kind": "notify", "title": "Heard a ping", "severity": "info"}],
            policy=policy(max_runs=1),
        )
    )
    bench.observe()
    bench.observe()
    bench.project()
    bench.settle(121)
    assert bench.outcomes(stored) == [("skipped", "stale_event")] * 2

    bench.observe()
    bench.observe()
    bench.settle()
    first, over_limit = bench.runs(stored)[-2:]
    assert (first.outcome, over_limit.outcome) == ("acted", "summary")
    assert over_limit.repeated == 1
    assert [
        notice.count
        for notice in bench.rules.attention().items
        if notice.rule_id == stored.summary.id
    ] == [1]

    id = stored.summary.id
    saved = bench.rules.save(
        id, stored.summary.revision, replace(stored.draft, name="Ping notice"), ACTOR, str(uuid4())
    )
    paused = bench.rules.pause(id, saved.summary.revision, ACTOR, str(uuid4()))
    resumed = bench.rules.resume(id, paused.summary.revision, ACTOR, str(uuid4()), checked=True)
    disabled = bench.rules.disable(id, resumed.summary.revision, ACTOR, str(uuid4()))
    enabled = bench.rules.enable(id, disabled.summary.revision, ACTOR, str(uuid4()), checked=True)
    bench.engine = RuleEngine(PATTERNS.matches, bench.clock)

    bench.run_for(3600, every=3600)
    bench.observe()
    bench.settle()
    skipped = bench.runs(enabled)[-1]
    assert skipped.version == 2 and skipped.reason == "rule_rate_limit"
    assert skipped.next_at == first.started_at + timedelta(days=1)

    bench.clock.now = first.started_at + timedelta(days=1, seconds=-4)
    bench.run_for(1, every=1)
    bench.observe()
    bench.settle()
    assert bench.outcomes(enabled)[-1] == ("acted", None)


def test_rotating_forged_senders_stay_within_the_airtime_budget(bench: RuleBench) -> None:
    value = message_rule(cooldown_scope="node")
    stored = bench.enable(value)
    bench.configure(source_budget_ms=3_000, network_budget_ms=4_000)
    for index in range(90):
        bench.observe(RADIO_A, sender=0x20000000 + index)
        if index % 10 == 9:
            bench.settle(5)
    used = {item.kind: item.used_ms for item in bench.rules.settings().usage}
    assert 0 < used["radio"] <= 3_000 and used["network"] <= 4_000
    runs = bench.runs(stored)
    # A flood cannot grow the history either: the rest share one summary record.
    assert len(runs) <= 61
    assert runs[-1].outcome == "summary" and runs[-1].repeated > 20
    sent = sum(run.outcome == "acted" for run in runs)
    assert sent == bench.count(CommandRow) and sent < 20


def test_a_flood_cannot_fill_the_pending_list(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.rule_signals.MAX_PENDING_SIGNALS", 5)
    bench.enable()
    bench.step()
    for index in range(12):
        bench.observe(RADIO_A, sender=0x20000000 + index)
    bench.project()
    assert bench.signals() == 5 and bench.runtime().dropped_signals == 7
    assert bench.stored_text() == 5
    bench.settle()
    titles = [item.title for item in bench.rules.attention().items]
    assert any("dropped" in title for title in titles)


def test_losses_while_no_engine_ran_are_reported_once(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.rule_signals.MAX_PENDING_SIGNALS", 5)
    bench.enable()
    bench.step()
    for index in range(7):
        bench.observe(RADIO_A, sender=0x20000000 + index)
    bench.project()
    for _ in range(2):
        bench.engine = RuleEngine(PATTERNS.matches, bench.clock)
        bench.settle()
        notices = [item for item in bench.rules.attention().items if "dropped" in item.title]
        assert [item.count for item in notices] == [1]


@pytest.mark.parametrize(("seconds", "text"), [(11 * 60, "ping again"), (25 * 3600, "ping")])
def test_a_packet_id_that_a_radio_uses_again_is_a_new_message(
    bench: RuleBench, seconds: int, text: str
) -> None:
    stored = bench.enable(message_rule(cooldown_scope="node"))
    bench.step()
    bench.observe(RADIO_A, packet_id=77, text="ping")
    bench.settle()
    bench.run_for(seconds, every=seconds)
    bench.observe(RADIO_A, packet_id=77, text=text)
    bench.settle()
    assert len(bench.runs(stored)) == 2
    # A late copy still belongs to the second message.
    bench.observe(RADIO_B, packet_id=77, text=text)
    bench.settle()
    assert len(bench.runs(stored)) == 2


def test_message_text_exists_only_until_evaluation(bench: RuleBench) -> None:
    secret = "ping fictional-private-sentinel"
    store_channel(bench, enabled=False)
    # With channel saving off, only an interested rule needs the text.
    bench.observe(RADIO_A, text=secret)
    assert bench.stored_text() == 0
    bench.enable()
    bench.observe(RADIO_A, text=secret)
    bench.observe(RADIO_B, text=secret, packet_id=bench.packets)
    assert bench.stored_text() == 2
    bench.settle()
    assert bench.stored_text() == 0
    assert _database_text(bench).count(secret) == 0
    # The queued text is the rule's own, and it goes when the command no longer waits.
    assert bench.count(CommandTextRow) == 1


def test_an_invalid_reception_list_cannot_stall_later_signals(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.project()
    with bench.session() as session:
        broken = session.scalar(select(RuleSignalRow).where(RuleSignalRow.kind == "message"))
        assert broken is not None
        session.execute(
            update(RuleSignalRow).where(RuleSignalRow.key == broken.key).values(receptions=1)
        )
    bench.clock.advance(1)
    bench.observe(RADIO_A)
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]
    assert bench.count(RuleSignalRow, RuleSignalRow.processed_at.is_(None)) == 0


def test_a_rule_without_a_text_condition_stores_no_text(bench: RuleBench) -> None:
    store_channel(bench, enabled=False)
    value = message_rule()
    value["conditions"]["items"] = []
    stored = bench.enable(value)
    bench.observe(RADIO_A, text="fictional-private-sentinel")
    assert "fictional-private-sentinel" not in _database_text(bench)
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]


def test_other_channels_and_conditions_do_not_match(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, channel_index=1)
    bench.observe(RADIO_A, text="good morning")
    bench.settle()
    assert bench.runs(stored) == ()
    summary = bench.rules.rule(stored.summary.id).summary
    assert (summary.unmatched, summary.unmatched_reason) == (1, "no_match")


@pytest.mark.parametrize("matching_first", [True, False])
def test_text_from_another_channel_never_matches(bench: RuleBench, matching_first: bool) -> None:
    stored = bench.enable()
    # A forged packet can repeat a sender and packet ID with different text.
    copies = [(RADIO_A, 1, "ping"), (RADIO_B, 0, "hello")]
    for source, channel, text_ in copies if matching_first else copies[::-1]:
        bench.observe(source, packet_id=710, channel_index=channel, text=text_)
    bench.settle()
    summary = bench.rules.rule(stored.summary.id).summary
    assert bench.runs(stored) == () and summary.unmatched_reason == "no_match"
    assert not bench.queued()


def _database_text(bench: RuleBench) -> str:
    """Read every column of every table as text, as a backup or an export could."""
    parts: list[str] = []
    with bench.database.engine.connect() as connection:
        tables = connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        ).scalars()
        for table in list(tables):
            rows = connection.execute(text(f'SELECT t::text FROM "{table}" t')).scalars()
            parts.extend(rows)
    return "\n".join(parts)


def test_processed_signals_keep_their_key(bench: RuleBench) -> None:
    bench.enable()
    bench.observe(RADIO_A, sender=SENDER, packet_id=700)
    bench.settle()
    assert bench.count(RuleSignalRow, RuleSignalRow.processed_at.is_not(None)) == 1
    assert bench.count(RuleRunRow) == 1
