import { describe, expect, it } from "vitest";
import type { RuleCheck, RuleSummary } from "../../shared/rules-api";
import { defaultAction, draftFrom } from "./draft";
import { description, lastRun, problem, usage } from "./overview";

describe("overview", () => {
  it("describes the actual trigger, action, and limit", () => {
    const rule = draftFrom(null, "one").definition;
    rule.trigger = {
      kind: "freshness",
      change: "returned",
      after_seconds: 86400,
    };
    rule.actions = [defaultAction("request", "freshness")];
    rule.policy = { max_runs: 6, max_runs_window_seconds: 86400 };
    expect(description(rule)).toBe(
      "When a radio is heard again after 1 day, ask it for a traceroute. At most 6 times in a day.",
    );
    expect(usage(rule.policy, 2)).toBe("2 of 6 in 24 hours");
    expect(usage({ max_runs: 1, max_runs_window_seconds: 3600 }, 2)).toBe(
      "2 of 1 in 1 hour",
    );
    expect(usage({}, 0)).toBe("No limit");
  });
  it("names a missing field or permission before offering activation", () => {
    const check = (
      issues: RuleCheck["issues"],
      missing_permissions: string[],
    ) => ({ issues, missing_permissions }) as RuleCheck;
    expect(problem(check([], []))).toBe("");
    expect(problem(check([], ["radio:command"]))).toContain(
      "send radio commands",
    );
    expect(
      problem(
        check([{ path: "scope.network_id", code: "network_required" }], []),
      ),
    ).toBe("Select a mesh group.");
  });
  it("uses recorded targets and distinguishes unmatched events", () => {
    const now = "2026-12-28T12:00:00Z";
    const rule = { unmatched: 0, last_run: null } as RuleSummary;
    expect(lastRun(rule, now)).toBe("Has not run yet");
    expect(lastRun({ ...rule, unmatched: 1 }, now)).toBe("Did not match");
    expect(
      lastRun(
        {
          ...rule,
          last_run: {
            id: "a",
            operation: "traceroute",
            target_name: "Creek",
            outcome: "acted",
            reason: null,
            started_at: "2026-12-28T11:46:00Z",
          },
        },
        now,
      ),
    ).toBe("Sent to Creek, 14 minutes ago");
  });
});
