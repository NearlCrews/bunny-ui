import { describe, expect, it } from "vitest";
import type { RuleRun } from "../../shared/rules-api";
import { lines, runFacts, runGroups } from "./activity";
import { totals } from "./overview";

const run = (
  id: string,
  name = "Creek",
  reason = "target_interval",
): RuleRun => ({
  id,
  rule_id: "one",
  version: 1,
  trigger_kind: "freshness",
  occurred_at: "2026-12-28T12:00:00Z",
  started_at: "2026-12-28T12:00:00Z",
  outcome: "skipped",
  reason,
  next_at: "2026-12-28T13:00:00Z",
  repeated: 1,
  facts: { node: { name, id: name } },
  attempts: [],
});
describe("activity", () => {
  it("joins only adjacent equal runs, including across a page break", () => {
    const groups = runGroups([
      run("1"),
      run("2"),
      run("3", "Dune"),
      run("4"),
      run("5", "Creek", "cooldown"),
    ]);
    expect(groups.map((group) => group.count)).toEqual([2, 1, 1, 1]);
    const [first, second] = groups;
    if (!first || !second) throw new Error("Missing group");
    expect(lines(first, "2026-12-28T12:03:00Z", "all")[0]).toBe(
      "2 skipped: the radio was asked too recently",
    );
    expect(lines(first, "2026-12-28T12:03:00Z", "all", true)[0]).toBe(
      "At least 2 skipped: the radio was asked too recently",
    );
    expect(lines(second, "2026-12-28T12:03:00Z", "all")).toEqual([
      "Skipped: Dune",
      "3 minutes ago: the radio was asked too recently",
    ]);
    const [waiting] = runGroups([
      run("6", "Mill", "configured_hop_limit_unknown"),
    ]);
    if (!waiting) throw new Error("Missing group");
    expect(lines(waiting, "2026-12-28T12:03:00Z", "all")[1]).toContain(
      ": BunnyUI has not read",
    );
    expect(runFacts(second, {}).map((item) => item.name)).toContain(
      "Can run again",
    );
  });
  it("keeps combined rows separate, counting only matching outcomes under a filter", () => {
    const summary = {
      ...run("1"),
      outcome: "summary",
      repeated: 15,
      facts: { acted: 4, skipped: 11 },
    };
    const rows = [summary, run("2")];
    expect(runGroups(rows).map((group) => group.count)).toEqual([15, 1]);
    expect(runGroups(rows, "skipped").map((group) => group.count)).toEqual([
      11, 1,
    ]);
    expect(runGroups([summary], "acted")[0]?.count).toBe(4);
    expect(
      totals(
        {
          runs: [],
          next_after: null,
          acted_24h: 2,
          skipped_24h: 0,
          counts_incomplete: true,
        },
        false,
      ),
    ).toBe("at least 2 acted, at least 0 skipped");
  });
});

it("shows an applied notice before a skipped request and keeps its reason in the details", () => {
  const item = run("mixed");
  item.outcome = "acted";
  item.reason = null;
  item.facts = {};
  const skipped = {
    at: item.started_at,
    id: "request",
    position: 0,
    number: 1,
    kind: "request",
    decision: "skip",
    reason: "target_interval",
    next_at: item.next_at,
    operation: "traceroute",
    source_id: null,
    source_name: null,
    target_id: "one",
    target_name: "Creek",
    target_native_id: null,
    channel_index: 0,
    airtime_ms: 0,
    command_id: null,
    outcome: null,
    outcome_reason: null,
    retry_at: null,
  };
  item.attempts = [
    skipped,
    {
      ...skipped,
      position: 1,
      id: "notice",
      kind: "notify",
      decision: "apply",
      operation: null,
      target_name: null,
      target_id: null,
      reason: null,
      channel_index: null,
      next_at: null,
    },
  ];
  const [group] = runGroups([item]);
  if (!group) throw new Error("Missing run");
  expect(lines(group, item.started_at, "all")[0]).toBe("Acted: Show a notice");
  expect(runFacts(group, {})).toContainEqual({
    name: "Other actions",
    value: "Traceroute, Creek, The radio was asked too recently.",
  });
});
