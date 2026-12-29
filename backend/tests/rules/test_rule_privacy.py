"""Message text and rule changes: what is kept, for how long, and what is recorded."""

import logging
from pathlib import Path
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_views import SettingsChange
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.storage import source_runtime
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.rule_tables import RuleMessageInputRow
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from sqlalchemy import select

from backend.tests.rules.bench import ACTOR, RADIO_A, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import scheduled

pytestmark = pytest.mark.integration
SENTINEL = "ping fictional-private-sentinel"


def bodies(bench: RuleBench) -> list[str | None]:
    with bench.session() as session:
        order = RuleMessageInputRow.created_at
        return list(session.scalars(select(RuleMessageInputRow.body).order_by(order)))


def test_a_stopped_worker_keeps_no_text(bench: RuleBench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_runtime, "utc_now", bench.clock)
    stored = bench.enable()
    bench.step()
    bench.observe(RADIO_A, text=SENTINEL)
    assert bodies(bench) == [SENTINEL]
    # The source keeps receiving, but no engine will act on these messages in time.
    bench.clock.advance(180)
    bench.observe(RADIO_A, text=SENTINEL)
    assert bodies(bench) == [SENTINEL, None]
    # Its regular health report removes the first text when its time is over.
    bench.clock.advance(421)
    runtime = SourceRuntimeRepository(bench.database)
    assert runtime.health(runtime.load(RADIO_A, 1), SourceHealth(state="connected"))
    assert bodies(bench) == [None]
    bench.settle()
    assert {reason for _, reason in bench.outcomes(stored)} == {"stale_event"}
    bench.observe(RADIO_A)
    bench.settle()
    assert bench.outcomes(stored)[-1] == ("acted", None)


def test_text_reaches_no_log_and_no_spool(
    bench: RuleBench,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    delivered: list[IngestionDelivery] = []
    append = bench.ingestion.append

    def keep(delivery: IngestionDelivery) -> object:
        delivered.append(delivery)
        return append(delivery)

    monkeypatch.setattr(bench.ingestion, "append", keep)
    stored = bench.enable()
    bench.observe(RADIO_A, text=SENTINEL)
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]
    (delivery,) = [item for item in delivered if item.observation.message is not None]
    assert SENTINEL not in caplog.text and SENTINEL not in repr(delivery)
    directory = tmp_path / "spool"
    directory.mkdir(mode=0o700)
    assert ObservationSpool(directory).append(delivery)
    written = b"".join(path.read_bytes() for path in directory.iterdir())
    assert written and SENTINEL.encode() not in written


def test_every_change_adds_one_audit_entry(bench: RuleBench) -> None:
    rules, definition = (
        bench.rules,
        decode_definition(
            scheduled(
                trigger={"kind": "interval", "every_seconds": 60},
                actions=[{"kind": "notify", "title": SENTINEL, "severity": "info"}],
            )
        ),
    )

    def key() -> str:
        return str(uuid4())

    id = rules.create(definition, "custom", ACTOR, key()).summary.id
    rules.save(id, 1, definition, ACTOR, key())
    rules.enable(id, 2, ACTOR, key(), checked=True)
    bench.run_for(60)
    (notice,) = [item for item in rules.attention().items if item.kind == "rule"]
    rules.acknowledge(notice.id, ACTOR, key())
    rules.pause(id, 3, ACTOR, key())
    rules.resume(id, 4, ACTOR, key(), checked=True)
    rules.disable(id, 5, ACTOR, key())
    present = rules.settings()
    change = SettingsChange(True, present.source_budget_ms, present.network_budget_ms)
    rules.save_settings(change, present.revision, ACTOR, key(), checked=True)
    rules.delete(id, 6, ACTOR, key())
    with bench.session() as session:
        entries = session.scalars(select(AuditRow).order_by(AuditRow.id)).all()
    assert [(row.action, row.target_id, row.result) for row in entries] == [
        ("rule.create", id, "draft"),
        ("rule.save", id, "draft"),
        ("rule.enable", id, "version-1"),
        ("rule.acknowledge", notice.id, "acknowledged"),
        ("rule.pause", id, "paused"),
        ("rule.resume", id, "enabled"),
        ("rule.disable", id, "disabled"),
        ("rule.settings", "automation", "paused"),
        ("rule.delete", id, "deleted"),
    ]
    assert {row.actor_id for row in entries} == {ACTOR}
