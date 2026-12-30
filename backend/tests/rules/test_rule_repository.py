"""Drafts, versions, exact retries, and settings against PostgreSQL."""

from datetime import timedelta
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.commands import CommandState
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import RuleError
from bunnyui.domain.rule_templates import TEMPLATES, for_network
from bunnyui.domain.sources import SourceError, mesh_node_id
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.rule_maintenance import BATCH, sweep_rules
from bunnyui.storage.rule_tables import (
    RuleAttemptRow,
    RuleCooldownRow,
    RuleMessageInputRow,
    RuleNotificationRow,
    RuleRow,
    RuleRunRow,
    RuleSignalRow,
)
from sqlalchemy import func, select

from backend.tests.rules.bench import ACTOR, NETWORK, RADIO_A, SENDER_ID, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule, rule, scheduled

pytestmark = pytest.mark.integration


def refused(code: str, status: int, call: Any, *args: Any) -> None:
    with pytest.raises(RuleError) as caught:
        call(*args)
    assert (caught.value.code, caught.value.status) == (code, status)


def test_a_draft_change_does_not_alter_what_runs(bench: RuleBench) -> None:
    stored = bench.enable(message_rule(cooldown_seconds=30))
    id = stored.summary.id
    changed = decode_definition(
        rule(name="Another name", trigger={"kind": "message", "channels": [1]})
    )
    saved = bench.rules.save(id, stored.summary.revision, changed, ACTOR, str(uuid4()))
    assert saved.summary.draft_changed and saved.summary.name == "Answer a test message"
    bench.observe(RADIO_A)
    bench.settle()
    (run,) = bench.runs(stored)
    assert (run.outcome, run.version) == ("acted", 1)
    enabled = bench.rules.enable(id, saved.summary.revision, ACTOR, str(uuid4()), checked=True)
    assert enabled.summary.active_version == 2 and not enabled.summary.draft_changed
    # The version that the earlier run used is still readable.
    assert bench.rules.version(id, 1).definition == stored.draft


def test_a_stale_revision_changes_nothing(bench: RuleBench) -> None:
    stored = bench.enable()
    id = stored.summary.id
    enable = partial(bench.rules.enable, checked=True)
    for call in (enable, bench.rules.disable, bench.rules.pause):
        refused("revision_conflict", 409, call, id, 1, ACTOR, str(uuid4()))
    refused("revision_conflict", 409, bench.rules.save, id, 1, stored.draft, ACTOR, str(uuid4()))
    assert bench.rules.rule(id).summary.status == "enabled"


def test_an_exact_retry_repeats_nothing_and_a_changed_one_conflicts(bench: RuleBench) -> None:
    key, definition = str(uuid4()), decode_definition(rule())
    first = bench.rules.create(definition, "custom", ACTOR, key)
    assert bench.rules.create(definition, "custom", ACTOR, key) == first
    assert bench.count(RuleRow) == 1
    with pytest.raises(SourceError, match="idempotency_conflict"):
        bench.rules.create(decode_definition(scheduled()), "custom", ACTOR, key)
    enable_key = str(uuid4())
    enabled = bench.rules.enable(first.summary.id, 1, ACTOR, enable_key, checked=True)
    again = bench.rules.enable(first.summary.id, 1, ACTOR, enable_key, checked=True)
    assert again == enabled and enabled.summary.revision == 2
    with bench.session() as session:
        actions = list(session.scalars(select(AuditRow.action).order_by(AuditRow.occurred_at)))
    assert sorted(actions) == ["rule.create", "rule.enable"]


def test_the_audit_log_never_holds_rule_text(bench: RuleBench) -> None:
    value = message_rule()
    value["actions"] = [{"kind": "reply", "text": "fictional-private-sentinel"}]
    bench.enable(value)
    with bench.session() as session:
        rows = session.scalars(select(AuditRow)).all()
        shown = [f"{row.actor_id} {row.action} {row.target_id} {row.result}" for row in rows]
    assert shown and "fictional-private-sentinel" not in " ".join(shown)


def test_every_template_starts_disabled_and_can_be_enabled(bench: RuleBench) -> None:
    for template in TEMPLATES:
        definition = for_network(template, NETWORK)
        created = bench.rules.create(definition, "template", ACTOR, str(uuid4()))
        assert created.summary.status == "disabled" and created.summary.active_version is None
        assert bench.rules.context(definition, None, ()).issues == ()
        bench.rules.enable(created.summary.id, 1, ACTOR, str(uuid4()), checked=True)
    bench.run_for(120)
    assert not bench.count(RuleRunRow, RuleRunRow.outcome == "failed")


@pytest.mark.parametrize("state", ["enabled", "paused", "disabled"])
def test_deletion_cancels_waiting_commands_and_keeps_airtime(bench: RuleBench, state: str) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.settle()
    id = stored.summary.id
    refused("revision_conflict", 409, bench.rules.delete, id, 1, ACTOR, str(uuid4()))
    assert bench.states() == [CommandState.QUEUED]
    used = bench.rules.settings().usage
    radio, network = used
    assert (radio.kind, radio.id, radio.name) == (
        "radio",
        bench.radio().physical_id,
        f"Fictional {RADIO_A}",
    )
    assert (network.kind, network.id, network.used_ms) == ("network", NETWORK, radio.used_ms)
    if state == "paused":
        stored = bench.rules.pause(id, 2, ACTOR, str(uuid4()))
    elif state == "disabled":
        stored = bench.rules.disable(id, 2, ACTOR, str(uuid4()))
    key = str(uuid4())
    bench.rules.delete(id, stored.summary.revision, ACTOR, key)
    bench.rules.delete(id, stored.summary.revision, ACTOR, key)
    assert bench.states() == [CommandState.CANCELED]
    refused("rule_not_found", 404, bench.rules.rule, id)
    assert bench.count(RuleRunRow) == 0
    assert bench.rules.settings().usage == used


def test_missing_objects_and_unproven_protocols_are_named(bench: RuleBench) -> None:
    def codes(value: dict[str, Any]) -> list[tuple[str, str]]:
        issues = bench.rules.context(decode_definition(value), None, ()).issues
        return [(item.path, item.code) for item in issues]

    other: dict[str, Any] = {"network_id": "network-two", "source_ids": []}
    assert codes(rule(scope=other)) == [("scope.network_id", "network_unavailable")]
    broker = {"network_id": NETWORK, "source_ids": ["broker"]}
    assert codes(rule(scope=broker)) == [("scope.source_ids", "direct_radio_required")]
    value = scheduled()
    value["actions"][0]["target"] = {
        "select": "nodes",
        "node_ids": ["node-missing"],
        "heard_within_seconds": 3600,
    }
    assert codes(value) == [("actions.0.target.node_ids", "node_unavailable")]


def test_runs_page_from_newest_to_oldest(bench: RuleBench) -> None:
    value = scheduled(
        trigger={"kind": "interval", "every_seconds": 60},
        actions=[{"kind": "notify", "title": "Reminder", "severity": "info"}],
    )
    stored = bench.enable(value)
    bench.run_for(300, every=30)
    first = bench.rules.runs(stored.summary.id, None, 3)
    second = bench.rules.runs(stored.summary.id, first.next_after, 3)
    times = [run.started_at for run in (*first.runs, *second.runs)]
    assert len(times) == 5 and times == sorted(times, reverse=True)
    assert second.next_after is None
    refused("invalid_page_cursor", 422, bench.rules.runs, stored.summary.id, "missing", 3)
    # The same open notice counts up, and an acknowledged one starts again.
    (notice,) = bench.rules.attention().items
    assert notice.count == 5 and notice.can_acknowledge
    bench.rules.acknowledge(notice.id, ACTOR, str(uuid4()))
    assert bench.rules.attention().total == 0
    bench.run_for(60)
    assert bench.rules.attention().items[0].count == 1


def test_attention_lists_present_problems(bench: RuleBench) -> None:
    assert bench.rules.attention().items == ()
    bench.enable()
    bench.report(RADIO_A, state="network_error")
    bench.clock.advance(120)
    items = {item.kind: item for item in bench.rules.attention().items}
    assert items["source"].source_id is not None and not items["source"].can_acknowledge
    # No engine step finished in the last two minutes.
    assert items["engine"].reason == "rule_engine_stopped"
    bench.report()
    bench.step()
    assert bench.rules.attention().items == ()


def test_attention_names_each_radio_with_conflicting_public_keys(bench: RuleBench) -> None:
    other_native = 0x0B000002
    other_id = mesh_node_id(NETWORK, other_native)
    bench.introduce(other_native)
    bench.step()
    names = {SENDER_ID: "Fixture Ridge", other_id: "Fixture Creek"}
    for node_id, name in names.items():
        bench.set_node(node_id, name=name)
        bench.set_identity(node_id, identity_state="conflicted")

    attention = bench.rules.attention()
    assert attention.total == 2
    assert {item.node_id: item.node_name for item in attention.items} == names
    for item in attention.items:
        assert item.id == f"identity:{item.node_id}"
        assert item.reason == "identity_review_needed"
        assert not item.can_acknowledge

    bench.set_identity(SENDER_ID, identity_state="operator_pinned")
    remaining = bench.rules.attention()
    assert remaining.total == 1
    assert [item.node_id for item in remaining.items] == [other_id]


def test_each_maintenance_sweep_bounds_expired_node_cooldowns(bench: RuleBench) -> None:
    rule_id = bench.enable(message_rule()).summary.id
    now = bench.clock.now
    with bench.session() as session:
        session.add_all(
            RuleCooldownRow(rule_id=rule_id, key=f"node-{number}", until=now - timedelta(seconds=1))
            for number in range(BATCH + 1)
        )
        session.add(
            RuleCooldownRow(rule_id=rule_id, key="still-active", until=now + timedelta(days=1))
        )
        assert sweep_rules(session, now) == BATCH
        remaining = select(func.count()).select_from(RuleCooldownRow)
        assert session.scalar(remaining) == 2
        assert sweep_rules(session, now) == 1
        assert session.scalars(select(RuleCooldownRow.key)).all() == ["still-active"]


def test_maintenance_keeps_recent_history_and_removes_old_input(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.settle()
    bench.observe(RADIO_A)
    now = bench.clock.now

    def sweep(days: float) -> None:
        bench.clock.now = now
        bench.clock.advance(days * 86_400)
        with bench.projector.transaction() as session:
            sweep_rules(session, bench.clock.now)

    sweep(0)
    assert bench.stored_text() == 1 and bench.count(RuleCooldownRow) == 1
    # Ten minutes are the most that unread text can stay.
    sweep(11 / 1440)
    assert bench.count(RuleMessageInputRow) == 0 and bench.count(RuleCooldownRow) == 0
    assert bench.count(RuleSignalRow) == 1
    sweep(1.1)
    assert bench.count(RuleSignalRow) == 0 and len(bench.runs(stored)) == 1
    sweep(91)
    assert bench.count(RuleRunRow) == 0 and bench.count(RuleAttemptRow) == 0
    assert bench.count(RuleNotificationRow) == 0


def test_history_summaries_keep_counts_and_flag_unknown_or_partial_hours(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.rule_runs.MAX_RUNS_PER_HOUR", 0)
    stored = bench.enable(rule(actions=[{"kind": "notify", "title": "Ping", "severity": "info"}]))
    id = stored.summary.id
    bench.observe()
    bench.settle()
    bench.observe()
    bench.settle()
    page = bench.rules.runs(id, None, 1)
    (summary,) = page.runs
    assert summary.repeated == 2
    last = bench.rules.rule(id).summary.last_run
    assert last and last.started_at.isoformat() == summary.facts["last_at"]
    assert (page.acted_24h, page.skipped_24h, page.counts_incomplete) == (1, 1, False)
    assert bench.rules.runs(id, None, 1, "skipped").runs == page.runs
    assert bench.rules.runs(id, None, 1, "acted").runs == page.runs
    bench.clock.advance(86399)
    partial = bench.rules.runs(id, None, 1)
    assert partial.acted_24h == 0 and partial.counts_incomplete
    bench.clock.advance(2)
    assert not bench.rules.runs(id, None, 1).counts_incomplete
    with bench.session() as session:
        row = session.get(RuleRunRow, summary.id)
        assert row
        row.facts = {}
    bench.clock.now = summary.started_at
    legacy = bench.rules.runs(id, None, 1)
    assert legacy.counts_incomplete and legacy.runs[0].repeated == 2
