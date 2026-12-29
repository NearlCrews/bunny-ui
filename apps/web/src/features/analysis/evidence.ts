import type {
  AnalysisResult,
  ChangeEvent,
  EvidenceView,
  Fact,
  RunView,
  Series,
  SourceCoverage,
  Subject,
} from "../../shared/analysis-api";
import { eventText, metricLabel, type Names, subjectLabel } from "./labels";

export const evidenceSubject = (item: EvidenceView): Subject | null =>
  (item.fact ?? item.event ?? item.series)?.subject ?? null;

/** Name evidence in words, because "E3" alone tells a screen reader nothing. */
export function evidenceTitle(item: EvidenceView, names: Names): string {
  if (item.event) return eventText(item.event, names);
  const value = item.fact ?? item.series;
  return value
    ? `${metricLabel(value.metric)}, ${subjectLabel(value.subject, names)}`
    : item.name;
}

export function citedNames(run: RunView): Set<string> {
  const { answer } = run;
  return new Set(
    answer
      ? [
          ...answer.evidence,
          ...answer.findings.flatMap((finding) => finding.evidence),
        ]
      : [],
  );
}

export interface FactRow {
  fact: Fact;
  parents: Fact[];
  /** The same value for the period before. */
  earlier?: Fact;
}

const sameWindow = (
  first: Fact["window"],
  second: Fact["window"] | null | undefined,
): boolean => first.since === second?.since && first.until === second.until;

/** Show a change with its two values, and one value of both compared periods, as one row. */
export function factRows(
  facts: readonly Fact[],
  baseline?: Fact["window"] | null,
): FactRow[] {
  const known = new Map(facts.map((fact) => [fact.id, fact]));
  const rows = facts.map((fact) => ({
    fact,
    parents: (fact.parents ?? []).flatMap((id) => known.get(id) ?? []),
  }));
  const used = new Set(
    rows.flatMap((row) =>
      row.parents.length === 2 ? row.parents.map((fact) => fact.id) : [],
    ),
  );
  const alike = new Map<string, FactRow[]>();
  for (const row of rows) {
    if (used.has(row.fact.id)) continue;
    const { metric, subject, slot, basis } = row.fact;
    const key = JSON.stringify([metric, subject, slot, basis]);
    alike.set(key, [...(alike.get(key) ?? []), row]);
  }
  return [...alike.values()].flatMap((group) => {
    const [first, second] = group.toSorted((a, b) =>
      b.fact.window.since.localeCompare(a.fact.window.since),
    );
    return group.length === 2 &&
      first &&
      second &&
      !first.parents.length &&
      sameWindow(second.fact.window, baseline)
      ? [{ ...first, earlier: second.fact }]
      : group;
  });
}

/** The rows of the evidence list. The chart shows a series, so only a cited one is a row. */
export function listedEvidence(run: RunView): {
  used: EvidenceView[];
  others: EvidenceView[];
} {
  const cited = citedNames(run);
  return {
    used: run.evidence.filter((item) => cited.has(item.name)),
    others: run.evidence.filter(
      (item) => !cited.has(item.name) && !item.series,
    ),
  };
}

export interface PeriodCoverage {
  window: Fact["window"];
  coverage: SourceCoverage[];
}
/** The collection of each period that the results use, once for each period. */
export function periodCoverage(
  results: ReadonlyArray<
    Pick<
      AnalysisResult,
      "window" | "baseline" | "coverage" | "baseline_coverage"
    >
  >,
): PeriodCoverage[] {
  const periods = new Map<string, PeriodCoverage>();
  const add = (
    window: Fact["window"] | null,
    coverage: SourceCoverage[] = [],
  ): void => {
    const key = `${window?.since} ${window?.until}`;
    if (window && coverage.length && !periods.has(key))
      periods.set(key, { window, coverage });
  };
  for (const item of results) {
    add(item.window, item.coverage);
    add(item.baseline, item.baseline_coverage);
  }
  return [...periods.values()];
}

export function runSeries(run: RunView): Series[] {
  return run.evidence.flatMap((item) => item.series ?? []);
}
export function runEvents(run: RunView): ChangeEvent[] {
  return run.evidence.flatMap((item) => item.event ?? []);
}
