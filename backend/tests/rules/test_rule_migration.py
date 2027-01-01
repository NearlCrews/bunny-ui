"""Revision 16 on a populated database: known nodes, lossless return, and refused downgrades."""

from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import NeighborEntry, NeighborReport
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.migrations import migrate
from sqlalchemy import select, text

from backend.tests.evidence.support import downgrade
from backend.tests.messages.support import store_channel
from backend.tests.rules.bench import ACTOR, SENDER, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import policy, rule
from backend.tests.rules.test_rule_sends import manual

pytestmark = pytest.mark.integration
BEFORE = "20261224_15"


def rows(bench: RuleBench, table: str) -> list[tuple[Any, ...]]:
    with bench.database.session() as session:
        return sorted(tuple(row) for row in session.execute(text(f"SELECT * FROM {table}")))


def tables(bench: RuleBench) -> set[str]:
    with bench.database.session() as session:
        return set(
            session.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )
        )


def test_the_upgrade_learns_known_nodes_from_retained_history(bench: RuleBench) -> None:
    second = SENDER + 1
    bench.introduce(second)
    bench.report_neighbors(NeighborReport(SENDER, (NeighborEntry(second, 5.0),)))
    bench.settle()
    kept = {name: rows(bench, name) for name in ("node_heard", "neighbor_pair")}
    assert len(kept["node_heard"]) == 2 and len(kept["neighbor_pair"]) == 1
    history = rows(bench, "node_identity_projection")

    downgrade(bench.database, BEFORE)
    assert not {name for name in tables(bench) if name.startswith("rule")}
    assert not {"radio_command_text", "node_heard", "neighbor_pair"} & tables(bench)
    migrate(bench.database)

    assert bench.database.schema_ready()
    # Nodes that were already heard never look new to a rule after the upgrade.
    assert {name: rows(bench, name) for name in kept} == kept
    assert rows(bench, "node_identity_projection") == history


def test_a_saved_rule_prevents_the_downgrade(bench: RuleBench) -> None:
    bench.enable()
    before = rows(bench, "rule")
    with pytest.raises(RuntimeError, match="saved rules prevent"):
        downgrade(bench.database, BEFORE)
    assert bench.database.schema_ready()
    assert rows(bench, "rule") == before


def test_a_stored_channel_message_prevents_the_downgrade(bench: RuleBench) -> None:
    store_channel(bench, enabled=False)
    stored = bench.enable()
    bench.observe()
    bench.settle()
    assert len(bench.queued()) == 1
    rule_id = stored.summary.id
    current = bench.rules.disable(rule_id, stored.summary.revision, ACTOR, str(uuid4()))
    bench.rules.delete(rule_id, current.summary.revision, ACTOR, str(uuid4()))
    assert rows(bench, "rule") == []
    with pytest.raises(RuntimeError, match="stored channel messages prevent"):
        downgrade(bench.database, BEFORE)
    assert bench.database.schema_ready()


def test_earlier_commands_survive_and_start_no_rule(bench: RuleBench) -> None:
    manual(bench)
    # One that a session finished, and one that still waits.
    finished = bench.claim()
    assert finished is not None
    bench.end_period(finished)
    waiting = manual(bench)
    before = {id: bench.commands.get(id) for id in (finished.request.id, waiting.request.id)}
    downgrade(bench.database, BEFORE)
    migrate(bench.database)
    assert {id: bench.commands.get(id) for id in before} == before
    with bench.session() as session:
        assert set(session.scalars(select(CommandRow.outcome_seen))) == {True}
    bench.report()
    watching = bench.enable(
        rule(
            trigger={"kind": "command_outcome", "outcomes": ["no_response"], "operations": []},
            conditions={"kind": "group", "match": "all", "items": []},
            actions=[{"kind": "notify", "title": "No response", "severity": "info"}],
            policy=policy(),
        )
    )
    bench.run_for(60)
    assert bench.runs(watching) == ()
    added = manual(bench)
    with bench.session() as session:
        row = session.get(CommandRow, added.request.id)
        assert row is not None and not row.outcome_seen


def test_the_downgrade_removes_work_that_the_earlier_release_cannot_read(bench: RuleBench) -> None:
    created = bench.rules.create(decode_definition(rule()), "custom", ACTOR, str(uuid4()))
    bench.rules.delete(created.summary.id, 1, ACTOR, str(uuid4()))
    kinds = text("SELECT count(*) FROM committed_work WHERE kind = 'rules.changed'")
    assert bench.scalar(kinds) > 0
    downgrade(bench.database, BEFORE)
    assert bench.scalar(kinds) == 0
