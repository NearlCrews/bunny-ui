"""Rules that watch state report changes, and never the state that they found."""

from typing import Any

import pytest
from bunnyui.domain.ingestion import NeighborEntry, NeighborReport
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rule_subjects import MAX_EVENTS

from backend.tests.rules.bench import BROKER, RADIO_A, RADIO_B, SENDER, SENDER_ID, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import policy, request, rule

pytestmark = pytest.mark.integration
OTHER = 0x0B000002


def watcher(trigger: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return rule(
        **{
            "name": "Watch the mesh",
            "trigger": trigger,
            "conditions": {"kind": "group", "match": "all", "items": []},
            "actions": [{"kind": "notify", "title": "Something changed", "severity": "warning"}],
            "policy": policy(),
            **changes,
        }
    )


SILENT = {"kind": "freshness", "change": "silent", "after_seconds": 3600}
RETURNED = {"kind": "freshness", "change": "returned", "after_seconds": 3600}
HOT = {
    "kind": "threshold",
    "metric": "temperature",
    "direction": "above",
    "value": 310.0,
    "clear_value": 305.0,
}


def test_nodes_that_are_already_silent_are_not_reported(bench: RuleBench) -> None:
    bench.introduce(OTHER)
    bench.clock.advance(7200)
    bench.report()
    stored = bench.enable(watcher(SILENT))
    bench.run_for(7200, every=60)
    assert bench.runs(stored) == ()


def test_a_node_that_falls_silent_is_reported_once_and_can_return(bench: RuleBench) -> None:
    silent, returned = bench.enable(watcher(SILENT)), bench.enable(watcher(RETURNED))
    bench.run_for(3000, every=60)
    bench.introduce(SENDER)
    bench.run_for(3000, every=60)
    assert bench.runs(silent) == ()
    bench.run_for(3600, every=60)
    (run,) = bench.runs(silent)
    assert run.facts["node"]["id"] == SENDER_ID and run.facts["details"]["change"] == "silent"
    assert bench.runs(returned) == ()
    bench.introduce(SENDER)
    bench.run_for(120, every=30)
    assert len(bench.runs(returned)) == 1 and len(bench.runs(silent)) == 1


def test_a_stopped_collector_makes_no_node_silent(bench: RuleBench) -> None:
    stored = bench.enable(watcher(SILENT))
    bench.run_for(600, every=60)
    for _ in range(120):
        bench.clock.advance(60)
        bench.report(state="network_error")
        bench.step()
    # Collection starts again. Nobody listened for the last two hours.
    bench.run_for(3000, every=60)
    assert bench.runs(stored) == ()
    bench.run_for(900, every=60)
    assert len(bench.runs(stored)) == 1


def test_worker_downtime_makes_no_node_silent(bench: RuleBench) -> None:
    stored = bench.enable(watcher(SILENT))
    bench.run_for(600, every=60)
    bench.clock.advance(86_400)
    bench.report()
    bench.engine = RuleEngine(Re2Patterns().matches, bench.clock)
    bench.run_for(3000, every=60)
    assert bench.runs(stored) == ()


def test_a_threshold_reports_a_crossing_and_waits_until_it_clears(bench: RuleBench) -> None:
    bench.introduce(SENDER)
    stored = bench.enable(watcher(HOT))
    bench.run_for(60)
    for value in (300, 311, 308, 312, 304, 315):
        bench.clock.advance(20)
        bench.measure(value)
        bench.run_for(20, every=20)
    runs = bench.runs(stored)
    assert [run.facts["details"]["value"] for run in runs] == [311.0, 315.0]


def test_a_value_that_is_already_past_its_limit_is_only_shown(bench: RuleBench) -> None:
    bench.measure(320)
    shows = bench.enable(watcher(HOT))
    sends = bench.enable(watcher(HOT, actions=[*watcher(HOT)["actions"], request()]))
    bench.run_for(90)
    assert len(bench.runs(shows)) == 1
    # A rule that transmits acts only on what happens while it runs.
    assert bench.runs(sends) == ()


def test_an_old_value_is_not_reported_at_the_first_look(bench: RuleBench) -> None:
    bench.measure(320)
    bench.clock.advance(86_400 + 60)
    stored = bench.enable(watcher(HOT))
    bench.run_for(60)
    # Another packet of the radio makes the old value no newer.
    bench.introduce(SENDER)
    bench.run_for(60)
    assert bench.runs(stored) == ()
    bench.measure(320)
    bench.run_for(60)
    assert len(bench.runs(stored)) == 1


def test_values_that_waited_in_a_backlog_are_shown(bench: RuleBench) -> None:
    stored = bench.enable(watcher(HOT))
    bench.run_for(60)
    radios = [SENDER + number for number in range(MAX_EVENTS + 5)]
    for radio in radios:
        bench.measure(320, sender=radio)
    bench.clock.advance(3600)
    bench.run_for(90)
    assert {run.outcome for run in bench.runs(stored)} == {"acted"}
    assert len(bench.runs(stored)) == len(radios)


def test_only_an_alert_uses_what_a_radio_reports_about_itself(bench: RuleBench) -> None:
    shows = bench.enable(watcher(HOT))
    sends = bench.enable(watcher(HOT, actions=[*watcher(HOT)["actions"], request()]))
    bench.run_for(60)
    bench.measure(320, ingest_class="local_report")
    bench.run_for(60)
    assert (len(bench.runs(shows)), len(bench.runs(sends))) == (1, 0)


def test_a_value_that_crossed_while_the_engine_was_stopped_is_shown(bench: RuleBench) -> None:
    bench.measure(300)
    stored = bench.enable(watcher(HOT))
    bench.run_for(60)
    bench.measure(320)
    bench.clock.advance(3600)
    bench.run_for(60)
    assert len(bench.runs(stored)) == 1


def test_a_cached_measurement_crosses_nothing(bench: RuleBench) -> None:
    from bunnyui.domain.ingestion import TelemetryValue

    bench.measure(300)
    stored = bench.enable(watcher(HOT))
    bench.run_for(30)
    bench.observe(
        text=None,
        port=67,
        packet_type="telemetry",
        ingest_class="device_cache",
        telemetry=(TelemetryValue("temperature", 330, "K"),),
    )
    bench.project()
    bench.run_for(60)
    assert bench.runs(stored) == ()


def test_source_health_is_reported_after_its_period(bench: RuleBench) -> None:
    stopped = bench.enable(
        watcher({"kind": "source_health", "change": "stopped", "for_seconds": 300})
    )
    recovered = bench.enable(
        watcher({"kind": "source_health", "change": "recovered", "for_seconds": 300})
    )
    bench.run_for(60)

    def outage(seconds: int) -> None:
        for _ in range(0, seconds, 30):
            bench.clock.advance(30)
            bench.report(RADIO_A, BROKER)
            bench.report(RADIO_B, state="network_error")
            bench.step()

    # A short interruption is not an outage.
    outage(120)
    bench.run_for(120)
    assert bench.runs(stopped) == ()
    outage(420)
    (run,) = bench.runs(stopped)
    assert run.facts["source"] == {"id": RADIO_B, "name": "Fictional radio-b"}
    assert bench.runs(recovered) == ()
    bench.run_for(420)
    assert len(bench.runs(recovered)) == 1 and len(bench.runs(stopped)) == 1


def test_a_node_is_first_heard_once(bench: RuleBench) -> None:
    stored = bench.enable(watcher({"kind": "node_first_heard"}))
    bench.introduce(SENDER)
    bench.observe(sender=0x0B000050, text=None, port=4, ingest_class="device_cache")
    bench.introduce(OTHER)
    bench.introduce(OTHER, source_id=RADIO_B)
    bench.settle()
    runs = bench.runs(stored)
    assert [run.facts["node"]["name"] for run in runs] == ["Node b000002"]


def test_new_neighbor_evidence_is_reported_once_for_each_pair(bench: RuleBench) -> None:
    def report(*neighbors: int) -> NeighborReport:
        return NeighborReport(SENDER, tuple(NeighborEntry(item, 4.0) for item in neighbors))

    bench.report_neighbors(report(OTHER))
    stored = bench.enable(watcher({"kind": "neighbor_first_reported"}))
    bench.report_neighbors(report(OTHER))
    bench.settle()
    assert bench.runs(stored) == ()
    bench.report_neighbors(report(OTHER, 0x0B000003, 0x0B000004))
    bench.report_neighbors(report(0x0B000004))
    bench.settle()
    (run,) = bench.runs(stored)
    assert run.facts["details"]["new_neighbors"] == 2


def test_a_rule_can_watch_the_node_that_caused_it(bench: RuleBench) -> None:
    bench.enable(
        watcher({"kind": "node_first_heard"}, actions=[{"kind": "watch", "watched": True}])
    )
    bench.introduce(OTHER)
    bench.settle()
    bench.project()
    from bunnyui.domain.sources import mesh_node_id

    with bench.session() as session:
        assert session.get(NodeProjection, mesh_node_id("network-one", OTHER)).watched


def test_nodes_that_returned_during_downtime_are_not_reported(bench: RuleBench) -> None:
    stored = bench.enable(watcher(RETURNED))
    bench.run_for(7200, every=60)
    # The node was silent when the worker stopped, and it was heard again before it started.
    bench.introduce(SENDER)
    bench.clock.advance(900)
    bench.report()
    bench.engine = RuleEngine(Re2Patterns().matches, bench.clock)
    bench.run_for(300)
    assert bench.runs(stored) == ()
    # The next silence and return are news again.
    bench.run_for(7200, every=60)
    bench.introduce(SENDER)
    bench.run_for(60)
    assert bench.outcomes(stored) == [("acted", None)]


def test_a_return_known_only_from_a_backlog_is_recorded_as_stale(bench: RuleBench) -> None:
    stored = bench.enable(watcher(RETURNED))
    bench.run_for(7200, every=60)
    heard = bench.clock.now
    bench.run_for(600, every=60)
    bench.observe(sender=SENDER, text=None, port=4, received_at=heard)
    bench.project()
    bench.run_for(30)
    assert bench.outcomes(stored) == [("skipped", "stale_event")]
