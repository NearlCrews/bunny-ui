import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import type { RuleSummary } from "../../shared/rules-api";
import {
  actionLabels,
  fieldLabels,
  issueLabels,
  label,
  reasonLabels,
  ruleSentence,
  targetLabels,
  triggerLabels,
} from "./labels";

const backend = resolve(
  import.meta.dirname,
  "../../../../../backend/src/bunnyui",
);
const source = (path: string): string =>
  readFileSync(resolve(backend, path), "utf8");
const contract = JSON.parse(
  readFileSync(
    resolve(
      import.meta.dirname,
      "../../../../../contracts/foundation-openapi.json",
    ),
    "utf8",
  ),
) as {
  components: {
    schemas: Record<
      string,
      {
        enum?: string[];
        properties?: Record<string, { const?: string }>;
      }
    >;
  };
};

function enumeration(path: string, name: string): string[] {
  const body = source(path).split(`class ${name}(StrEnum):`)[1] ?? "";
  const end = body.search(/\n\S/);
  return [...body.slice(0, end).matchAll(/= "([a-z_]+)"/g)].map(
    (match) => match[1] ?? "",
  );
}

const kinds = (suffix: string): string[] =>
  Object.entries(contract.components.schemas)
    .filter(([name]) => name.endsWith(suffix))
    .map(([, schema]) => schema.properties?.kind?.const ?? "")
    .filter(Boolean);

function expectLabels(
  codes: readonly string[],
  labels: Readonly<Record<string, string>>,
  atLeast: number,
): void {
  expect(codes.length).toBeGreaterThanOrEqual(atLeast);
  expect(codes.filter((code) => !labels[code])).toEqual([]);
}

describe("rule labels", () => {
  it("explains every reason that the service can record", () => {
    expectLabels(
      [
        ...enumeration("domain/rule_limits.py", "Skip"),
        ...enumeration("domain/rule_events.py", "InputRefusal"),
      ],
      reasonLabels,
      35,
    );
  });

  it("says how to correct every problem in a definition", () => {
    const codes = [
      ...source("domain/rule_checks.py").matchAll(
        /(?:add\([^)]*?|_check_range\([^)]*?)"([a-z_]+)",?\s*\)/g,
      ),
      ...source("storage/rule_views.py").matchAll(
        /RuleIssue\([^)]*?"([a-z_]+)"\)/g,
      ),
      ...source("runtime/text_patterns.py").matchAll(
        /"((?:unsupported_pattern|pattern_too)[a-z_]*)"/g,
      ),
    ].map((match) => match[1] ?? "");
    expectLabels(codes, issueLabels, 40);
  });

  it("names every event, field, action, and target of the contract", () => {
    expectLabels(kinds("Trigger-Output"), triggerLabels, 9);
    expectLabels(kinds("Action-Output"), actionLabels, 5);
    expectLabels(
      contract.components.schemas.ConditionField?.enum ?? [],
      fieldLabels,
      10,
    );
    expect(Object.keys(targetLabels)).toHaveLength(4);
  });

  it("keeps an unknown code readable", () => {
    expect(label(reasonLabels, "a_future_reason")).toBe("A future reason");
  });
});

describe("a rule in the list", () => {
  const now = new Date("2026-12-27T12:00:00Z");
  const rule = (values: Partial<RuleSummary> = {}) =>
    ({
      status: "enabled",
      draft_changed: false,
      last_run: null,
      next_run_at: null,
      unmatched: 0,
      transmits: false,
      ...values,
    }) as RuleSummary;

  it("says what it did last, and why nothing happened", () => {
    expect(ruleSentence(rule(), now)).toBe("Has not run yet.");
    expect(ruleSentence(rule({ unmatched: 3 }), now)).toBe(
      "Found no match yet.",
    );
    const last_run = {
      outcome: "skipped",
      reason: "cooldown",
      started_at: "2026-12-27T11:00:00Z",
    } as NonNullable<RuleSummary["last_run"]>;
    const text = ruleSentence(rule({ last_run, transmits: true }), now);
    expect(text).toMatch(/^Skipped .+\. The cooldown is still active\./);
    expect(text).toMatch(/Sends on the mesh\.$/);
    expect(ruleSentence(rule(), now, true)).toBe(
      "Has changes that are not saved. Has not run yet.",
    );
  });

  it("gives the next time only while the rule is on", () => {
    const next_run_at = "2026-12-27T13:00:00Z";
    expect(ruleSentence(rule({ next_run_at }), now)).toContain("Runs next");
    expect(
      ruleSentence(rule({ next_run_at, status: "paused" }), now),
    ).not.toContain("Runs next");
  });
});
