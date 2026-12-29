import { readFileSync } from "node:fs";
import { assert, describe, expect, it } from "vitest";
import type { AnalysisResult, Fact, RunScope } from "../../shared/analysis-api";
import {
  type AnalysisSession,
  newSession,
  type WorkspaceSource,
} from "../../shared/analysis-session";
import { IMPERIAL, METRIC } from "../../shared/units";
import { budgetProblems, dollars, micros } from "./budgets";
import {
  evidenceTitle,
  factRows,
  listedEvidence,
  periodCoverage,
  runSeries,
} from "./evidence";
import {
  exampleEvent,
  exampleRun,
  exampleSeries,
  exampleThread,
} from "./fixtures";
import {
  aliasNames,
  amount,
  collected,
  endedText,
  eventText,
  exclusionCount,
  exclusionText,
  factValue,
  metricLabel,
  money,
  sampleNote,
  sentOnly,
  sentText,
  unitLabel,
} from "./labels";
import { withLineBreaks } from "./payload";
import { coordinate, placeText } from "./places";
import { keyState, providerInput } from "./provider";
import {
  calculationQuery,
  daysOf,
  emptyView,
  filterNotes,
  NOT_LISTED,
  narrowed,
  questionOf,
  reveal,
  scopeOf,
  subjectOf,
  suggestions,
  viewKey,
  viewOf,
  viewOfRun,
  windowOf,
} from "./scope";
import {
  charts,
  domainOf,
  hourOfCycle,
  knownRange,
  plot,
  startsOf,
  valueAt,
  WIDTH,
} from "./series";

const NOW = "2026-12-25T00:00:00.000Z";
/** A period on the day of the examples, in hours. */
const at = (since: number, until: number) => ({
  since: new Date(Date.UTC(2026, 11, 24, since)).toISOString(),
  until: new Date(Date.UTC(2026, 11, 24, until)).toISOString(),
});
const names = aliasNames(exampleThread.aliases);
const links = [
  { id: "a", transmitter: "one", receiver: "two", evidence: "traceroute" },
  { id: "b", transmitter: "one", receiver: "two", evidence: "local_reception" },
];
const source = (changes: Partial<WorkspaceSource> = {}): WorkspaceSource => ({
  filters: { search: " ridge ", protocol: "", since: NOW, until: NOW },
  node: null,
  link: null,
  look: null,
  range: null,
  paused: false,
  sources: [{ id: "fictional-radio", name: "Fictional radio" }],
  nodes: [{ id: "one" }],
  links,
  nodeName: (id) => `Name of ${id}`,
  ...changes,
});
const session = (changes: Partial<AnalysisSession> = {}): AnalysisSession => ({
  ...newSession(),
  text: "Why?",
  ...changes,
});

describe("suggested questions", () => {
  const texts = (...args: Parameters<typeof suggestions>) =>
    suggestions(...args).map((item) => item.text);
  const barn = { id: "barn", name: "The Barn", text: "Quiet for 3 hours" };

  it("asks first about a radio that needs a look, with its records", () => {
    const [first] = suggestions(scopeOf(emptyView()), barn);
    expect(first?.text).toBe("Why is The Barn quiet?");
    // Its text can change before a repeated press, which must still be the same question.
    const { text: _, ...node } = barn;
    expect(first?.scope).toEqual({
      days: 7,
      view: { ...emptyView(), node },
    });
    const about = (text: string) =>
      texts(scopeOf(emptyView()), { ...barn, text })[0];
    expect(about("Battery is low")).toBe("Why is the battery of The Barn low?");
    expect(about("Low SNR")).toBe("What changed for The Barn?");
    expect(texts(scopeOf(emptyView()), null)).toHaveLength(3);
  });

  it("asks about the radio or the link that a person came from", () => {
    const view = { ...emptyView(), node: barn };
    for (const text of texts(scopeOf(view), null))
      expect(text).toContain("The Barn");
    const [link] = links;
    for (const text of texts(scopeOf(viewOf(source({ link }))), barn))
      expect(text).toContain("this link");
  });
});

describe("question scope", () => {
  it("takes the selection of the workspace and leaves its moving range out", () => {
    const [link] = links;
    const view = viewOf(source({ link }));
    expect(view.filters).toEqual({ search: " ridge ", protocol: "" });
    expect(subjectOf(view)).toBe("Name of one → Name of two");
    expect(subjectOf(emptyView())).toBe("Every radio");
    expect(subjectOf(viewOf(source()))).toBe("The radios in your filters");
  });

  it("starts with the range of a fixed view and with one day otherwise", () => {
    const range = { since: "2026-12-20T00:00:00Z", until: NOW };
    const fixed = scopeOf(viewOf(source({ range })));
    expect(windowOf(fixed, NOW)).toEqual(range);
    expect(windowOf(scopeOf(emptyView()), NOW)).toBeNull();
    expect(windowOf({ ...fixed, days: 7 }, NOW)?.since).toBe(
      "2026-12-18T00:00:00.000Z",
    );
  });

  it("knows when the map shows something else than the question covers", () => {
    const node = { id: "one", name: "Old name" };
    const first = viewOf(source({ node }));
    const renamed = viewOf(source({ node: { ...node, name: "New name" } }));
    expect(viewKey(first)).toBe(viewKey(renamed));
    expect(viewKey(first)).not.toBe(viewKey(viewOf(source())));
  });

  it("sends the scope of a new question, and nothing for a kept one", () => {
    const [link] = links;
    const scope = scopeOf(
      viewOf(source({ link, filters: { watched: "true", search: "" } })),
    );
    expect(questionOf(session(), scope, NOW, false)).toEqual({
      question: "Why?",
      thread_id: null,
      keep_scope: false,
      window: null,
      filters: { watched: true },
      transmitter: "one",
      receiver: "two",
    });
    expect(
      questionOf(session({ threadId: "thread" }), scope, NOW, true),
    ).toMatchObject({ keep_scope: true, filters: {}, transmitter: null });
  });

  it("replaces the node filter with the selected node", () => {
    const view = viewOf(
      source({ filters: { node: "two" }, node: { id: "one", name: "One" } }),
    );
    expect(Object.fromEntries(calculationQuery(scopeOf(view), NOW))).toEqual({
      node: "one",
      since: "2026-12-24T00:00:00.000Z",
      until: NOW,
    });
  });

  it("restores the scope of an earlier question without its fixed records", () => {
    const scope = viewOfRun(exampleRun.scope, names);
    expect(scope.days).toBe(1);
    expect(subjectOf(scope.view)).toBe("Fictional Ridge → Fictional Valley");
    const week = {
      ...exampleRun.scope,
      window: { since: "2026-12-18T00:00:00Z", until: NOW },
    };
    expect(viewOfRun(week, names).days).toBe(7);
  });

  it("names each filter, and never says only that there is one", () => {
    const filters = {
      network: "fictional-network",
      source: "fictional-radio",
      connection: "tcp",
    };
    const view = viewOf(source({ filters }));
    const notes = [
      "Network: fictional-network",
      "Connection: Fictional radio",
      "Wi-Fi or network",
    ];
    expect(filterNotes(view.filters, view.sourceName)).toEqual(notes);
    const again = viewOfRun(
      { ...exampleRun.scope, filters } as RunScope,
      names,
    );
    expect(filterNotes(again.view.filters, again.view.sourceName)).toEqual(
      notes,
    );
  });

  it("counts the days of a range of the map", () => {
    const range = { since: "2026-12-11T00:00:00Z", until: NOW };
    expect(daysOf(scopeOf(viewOf(source({ range }))))).toBe(14);
    expect(daysOf({ ...scopeOf(emptyView()), days: 7 })).toBe(7);
  });

  it("narrows to one link, and keeps the direction", () => {
    const next = narrowed(
      scopeOf(emptyView()),
      { transmitter: "fictional-valley", receiver: "fictional-ridge" },
      names,
    );
    expect(subjectOf(next.view)).toBe("Fictional Valley → Fictional Ridge");
  });
});

describe("selection on the map", () => {
  const run = (subject: Parameters<typeof reveal>[1]) => {
    const chosen: string[] = [];
    const text = reveal(source(), subject, (kind, id) =>
      chosen.push(`${kind}:${id}`),
    );
    return { chosen, text };
  };

  it("prefers the kind of evidence, and never takes the other direction", () => {
    const direction = { transmitter: "one", receiver: "two" };
    expect(run({ ...direction, evidence: "local_reception" }).chosen).toEqual([
      "link:b",
    ]);
    expect(run(direction).chosen).toEqual(["link:a"]);
    const other = run({ transmitter: "two", receiver: "one" });
    expect(other.chosen).toEqual([]);
    expect(other.text).toContain("This link is outside the time");
  });

  it("says when a radio is not shown", () => {
    expect(run({ node_id: "one" }).chosen).toEqual(["node:one"]);
    expect(run({ node_id: "gone" }).text).toContain("This radio is outside");
    const page = (subject: Parameters<typeof reveal>[1]) =>
      reveal(source(), subject, () => {}, NOT_LISTED);
    expect(page({ node_id: "gone" })).toBe(
      "BunnyUI cannot show this radio here. Search for it in All radios.",
    );
    expect(page({ transmitter: "two", receiver: "one" })).toContain(
      "BunnyUI cannot show this link here.",
    );
  });
});

function fixtureItem<T>(items: readonly T[], index: number): T {
  const item = items[index];
  assert(item !== undefined, `Expected fixture item at index ${index}`);
  return item;
}

describe("values and wording", () => {
  it("shows a change with its sign, and a share with its counts", () => {
    const change = exampleRun.evidence[0]?.fact;
    assert(change, "Expected a change fact");
    expect(factValue(change)).toBe("-6.5 dB");
    expect(amount(0.256, "ratio")).toBe("25.6%");
    expect(amount(0.0417, "per hour")).toBe("0.04 per hour");
    expect(amount(0, "per hour")).toBe("0 per hour");
    expect(amount(1, "h")).toBe("1 hour");
    expect(
      sampleNote({
        ...change,
        metric: "response_rate",
        sample_count: 3,
        denominator: 12,
      }),
    ).toBe("3 of 12 requests");
    expect(
      sampleNote({
        ...change,
        metric: "collection_share",
        sample_count: 43_200,
        denominator: 86_400,
      }),
    ).toBe("12 hours of known collection in 24 hours");
  });

  it("rounds a value as an answer about it does", () => {
    expect(amount(7.25, "dB")).toBe("7.25 dB");
    expect(amount(-0.25, "dB", { signed: true })).toBe("-0.25 dB");
    expect(amount(12.34, "per hour")).toBe("12.34 per hour");
    expect(amount(0.1234, "ratio")).toBe("12.3%");
  });

  it.each([
    [0, "degC", "0 °C", "32 °F"],
    [-17.8, "degC", "-17.8 °C", "0 °F"],
    [-40, "degC", "-40 °C", "-40 °F"],
    [16.8, "mm", "16.8 mm", "0.66 in"],
    [0, "mm", "0 mm", "0 in"],
    [0.1, "mm", "0.1 mm", "0.004 in"],
    [5.25, "m/s", "5.25 m/s", "11.7 mph"],
    [1013.25, "hPa", "1,013.25 hPa", "29.92 inHg"],
    [2.5, "km", "2.5 km", "1.55 mi"],
    [7.25, "dB", "7.25 dB", "7.25 dB"],
    [0.5, "ratio", "50%", "50%"],
    [62, "%", "62%", "62%"],
  ] as const)(
    "shows %d %s in both systems",
    (value, unit, metric, imperial) => {
      expect(amount(value, unit)).toBe(metric);
      expect(amount(value, unit, { units: METRIC })).toBe(metric);
      expect(amount(value, unit, { units: IMPERIAL })).toBe(imperial);
    },
  );

  it("uses the units of an answer unless a page asks for others", () => {
    const moved = {
      ...exampleEvent,
      kind: "node_moved" as const,
      amount: 2.5,
      unit: "km" as const,
    };
    expect(eventText(moved, names)).toBe("Fictional radio moved 2.5 km.");
    expect(eventText(moved, names, IMPERIAL)).toBe(
      "Fictional radio moved 1.55 mi.",
    );
    expect(unitLabel("degC")).toBe("°C");
    expect(unitLabel("degC", IMPERIAL)).toBe("°F");
    expect(unitLabel("count", IMPERIAL)).toBe("");
    const rain = exampleRun.evidence.find(
      ({ fact }) => fact?.unit === "mm",
    )?.fact;
    assert(rain, "Expected a rain fact");
    expect(factValue(rain)).toBe("16.8 mm");
    expect(factValue(rain, IMPERIAL)).toBe("0.66 in");
  });

  it("names each measure with the words of the service", () => {
    const text = readFileSync(
      new URL(
        "../../../../../backend/src/bunnyui/domain/analysis.py",
        import.meta.url,
      ),
      "utf8",
    );
    const metrics = [
      ...text.matchAll(/Metric\.([A-Z_]+): MetricDefinition\(\s*"([^"]+)"/g),
    ];
    expect(metrics.length).toBeGreaterThan(20);
    for (const [, metric, label] of metrics) {
      assert(metric, "Expected a metric identifier");
      expect(metricLabel(metric.toLowerCase() as Fact["metric"])).toBe(label);
    }
  });

  it("does not call a source without confirmed collection a stopped one", () => {
    // One reason stands for a stop, an unknown state, and less than one hour.
    expect(exclusionText("no_collection")).toBe(
      "In at least one period, less than one hour of collection is confirmed.",
    );
  });

  it("does not show the limit of a cut list as its total", () => {
    const count = (length: number, truncated: boolean) =>
      exclusionCount({
        truncated,
        exclusions: Array.from({ length }, () => ({
          reason: "too_few_samples",
        })),
      } as AnalysisResult);
    expect(count(50, true)).toBe("first 50");
    expect(count(50, false)).toBe("50");
    expect(count(7, true)).toBe("7");
  });

  it("counts only the evidence that its list shows", () => {
    const { used, others } = listedEvidence(exampleRun);
    // Three of the eight items are series that the answer does not cite.
    expect(exampleRun.evidence).toHaveLength(8);
    expect([...used, ...others]).toHaveLength(5);
  });

  it("shows the collection of each period once", () => {
    const [current, before] = [at(24, 48), at(0, 24)];
    const coverage = (seconds: number) => [
      {
        source_id: "one",
        connected_seconds: seconds,
        limited_seconds: 0,
        gap_seconds: 0,
        unknown_seconds: 86_400 - seconds,
        dropped: 0,
      },
    ];
    const result = {
      window: current,
      baseline: before,
      coverage: coverage(86_400),
      baseline_coverage: coverage(0),
    };
    const shown = periodCoverage([result, { ...result, baseline: null }]);
    expect(
      shown.map((item) => [
        item.window,
        collected(fixtureItem(item.coverage, 0)),
      ]),
    ).toEqual([
      [current, "100%"],
      [before, "Unknown"],
    ]);
  });

  it("never shows an unknown state as a source that did not collect", () => {
    const row = (connected: number, gap: number, unknown: number) =>
      collected({
        source_id: "one",
        dropped: 0,
        connected_seconds: connected,
        limited_seconds: 0,
        gap_seconds: gap,
        unknown_seconds: unknown,
      });
    expect(row(0, 0, 3600)).toBe("Unknown");
    expect(row(1800, 0, 1800)).toBe("At least 50%");
    expect(row(0, 3600, 0)).toBe("0%");
    expect(row(3600, 0, 0)).toBe("100%");
  });

  it("never shows a cost as nothing", () => {
    expect(money(0)).toBe("$0.00");
    expect(money(900)).toBe("less than $0.01");
    expect(money(12_300)).toBe("$0.01");
  });

  it("names the evidence in complete words", () => {
    expect(evidenceTitle(fixtureItem(exampleRun.evidence, 0), names)).toBe(
      "Change of the median SNR, Fictional Ridge → Fictional Valley",
    );
    expect(eventText(exampleEvent, names)).toBe(
      "The radio settings of Fictional radio changed from LongFast, 30 dBm to LongFast, 20 dBm.",
    );
    expect(endedText("a_code_of_a_later_version")).toBe(
      "The question ended without an answer.",
    );
  });

  it.each([
    ["LONG_FAST", "LONG_FAST", " changed, with the same preset LONG_FAST."],
    ["LONG_FAST", "other", " changed from LONG_FAST to custom settings."],
    ["other", "LONG_FAST", " changed from custom settings to LONG_FAST."],
  ])("says what changed from %s to %s", (before, after, text) => {
    expect(eventText({ ...exampleEvent, before, after }, names)).toBe(
      `The radio settings of Fictional radio${text}`,
    );
  });

  it("does not call custom settings a preset", () => {
    const event = { ...exampleEvent, before: "other", after: "other" };
    expect(eventText(event, names)).toBe(
      "The custom radio settings of Fictional radio changed.",
    );
  });

  it.each([
    [null, ""],
    [1, " (radio setup 1)"],
    [2, " (radio setup 2)"],
  ])("tells apart what radio setup %s of one link received", (setup, text) => {
    const [series] = exampleSeries;
    const subject = { ...series.subject, setup };
    expect(
      evidenceTitle({ name: "E1", series: { ...series, subject } }, names),
    ).toBe(`Median SNR, Fictional Ridge → Fictional Valley${text}`);
  });

  it("shows a change with its two values as one row", () => {
    const facts = exampleRun.evidence.flatMap((item) => item.fact ?? []);
    const rows = factRows(facts);
    expect(rows.map((row) => row.fact.id)).toEqual(["fact-1", "fact-5"]);
    expect(rows[0]?.parents.map((fact) => fact.value)).toEqual([7.5, 1]);
  });
});

it("shows one value of two compared periods as one row", () => {
  const facts = exampleRun.evidence.flatMap((item) => item.fact ?? []);
  const later = {
    ...fixtureItem(facts, 1),
    metric: "logical_packets" as const,
    id: "later",
  };
  const window = {
    since: "2026-12-23T00:00:00Z",
    until: "2026-12-24T00:00:00Z",
  };
  const before = { ...later, id: "before", window };
  expect(factRows([before, later], window)).toEqual([
    { fact: later, parents: [], earlier: before },
  ]);
  expect(factRows([before], window)).toEqual([{ fact: before, parents: [] }]);
});

it("never shows a forecast for the next days as a change from the past", () => {
  const past = exampleRun.evidence.find((item) => item.name === "E5")?.fact;
  assert(past, "Expected past weather evidence");
  const outlook = { ...past, id: "outlook", window: at(24, 72) };
  expect(factRows([past, outlook])).toEqual([
    { fact: past, parents: [] },
    { fact: outlook, parents: [] },
  ]);
});

describe("series", () => {
  it("keeps an unknown hour apart from zero", () => {
    const [snr, count] = exampleSeries;
    const hour = Date.parse("2026-12-24T09:30:00Z");
    expect(valueAt(snr, hour)?.value).toBeNull();
    expect(valueAt(count, hour)?.value).toBe(0);
  });

  it("puts all rows on one time axis", () => {
    const series = runSeries(exampleRun);
    const domain = domainOf(series);
    expect(startsOf(series)).toHaveLength(24);
    const shapes = series.map((item) => plot(item, domain));
    expect(shapes[0]?.lines.match(/M/g)?.length).toBeGreaterThanOrEqual(2);
    expect(shapes[2]?.low).toBe(0);
  });

  it("draws no amount for a period of rain with a missing hour", () => {
    const rain = exampleSeries[2];
    const points = rain.points.slice(0, 3).map((point, index) => ({
      ...point,
      value: fixtureItem([2.4, null, 1.2], index),
      sample_count: fixtureItem([6, 5, 6], index),
    }));
    const series = { ...rain, points };
    const { bars, unknown } = plot(series, domainOf([series]));
    expect(bars).toHaveLength(2);
    expect(unknown).toEqual([
      { x: expect.closeTo(1000 / 3), width: expect.closeTo(1000 / 3) },
    ]);
  });

  it("draws an unknown hour of rain apart from a dry one", () => {
    const rain = exampleSeries[2];
    const values = [0, null, 2];
    const item = {
      ...rain,
      points: rain.points.slice(0, 3).map((point, index) => ({
        ...point,
        value: fixtureItem(values, index),
      })),
    };
    const { bars, unknown } = plot(item, domainOf([item]));
    expect(unknown).toHaveLength(1);
    expect(unknown[0]?.x).toBeCloseTo(WIDTH / 3);
    expect(bars).toHaveLength(1);
    expect(bars[0]?.x).toBeCloseTo((2 * WIDTH) / 3);
  });

  it("states the known values, and not the limits of the axis", () => {
    const [snr] = exampleSeries;
    const battery = (values: Array<number | null>) => ({
      ...snr,
      metric: "battery_level" as const,
      unit: "%" as const,
      points: snr.points.slice(0, values.length).map((point, index) => ({
        ...point,
        value: fixtureItem(values, index),
      })),
    });
    const known = battery([60, null, 80]);
    expect(knownRange(known)).toEqual([60, 80]);
    expect(plot(known, domainOf([known]))).toMatchObject({ low: 0, high: 100 });
    expect(knownRange(battery([null, null]))).toBeNull();
  });

  it("gives series with other periods their own chart and table", () => {
    const [snr, count] = exampleSeries;
    const coarse = {
      ...snr,
      id: "coarse",
      points: snr.points
        .filter((_, index) => index % 6 === 0)
        .map((point) => ({
          ...point,
          until: new Date(
            Date.parse(point.since) + 6 * 3_600_000,
          ).toISOString(),
        })),
    };
    expect(charts([snr, coarse, count])).toEqual([[snr, count], [coarse]]);
  });
});

it("names the hours of a typical week, apart from dated values", () => {
  const [snr] = exampleSeries;
  const at = Date.parse("2026-12-24T12:00:00Z");
  const week = {
    ...snr,
    id: "week",
    metric: "typical_packets" as const,
    points: Array.from({ length: 168 }, (_, hour) => ({
      since: new Date(at + hour * 3_600_000).toISOString(),
      until: new Date(at + (hour + 1) * 3_600_000).toISOString(),
      value: 1,
      sample_count: 4,
    })),
  };
  expect(hourOfCycle(week, at)).toBe("Monday 00:00");
  expect(hourOfCycle(week, at + 167 * 3_600_000)).toBe("Sunday 23:00");
  expect(charts([week, snr])).toEqual([[week], [snr]]);
});

describe("settings", () => {
  it("reads an amount exactly, and refuses what is not one", () => {
    expect(micros("0.29")).toBe(290_000);
    expect(micros(dollars(25_000_000))).toBe(25_000_000);
    for (const text of ["", "1,5", "-1", "1.234", "1e3"])
      expect(micros(text)).toBeNull();
  });

  it("keeps the limits in order", () => {
    expect(budgetProblems({ run: "1", day: "5", month: "25" })).toEqual({});
    expect(budgetProblems({ run: "6", day: "5", month: "25" })).toHaveProperty(
      "run",
    );
    expect(budgetProblems({ run: "0", day: "x", month: "1001" })).toMatchObject(
      {
        run: expect.any(String),
        day: expect.any(String),
        month: expect.any(String),
      },
    );
  });

  it("rounds a value in the middle as the service does", () => {
    // These are the results of Python's round, which the service uses.
    for (const [text, rounded] of [
      ["-123.25", -123.2],
      ["-123.75", -123.8],
      ["123.25", 123.2],
      ["-123.35", -123.3],
      ["47.65", 47.6],
      ["0.35", 0.3],
      ["-0.05", -0.1],
    ] as const)
      expect(coordinate(text, 180)).toBe(rounded);
  });

  it("rounds a place before it leaves the page", () => {
    expect(coordinate("47.6062", 90)).toBe(47.6);
    expect(Object.is(coordinate("-0.01", 90), 0)).toBe(true);
    expect(coordinate("91", 90)).toBeNull();
    expect(coordinate("47,6", 90)).toBeNull();
    expect(placeText({ latitude: 47, longitude: -122.3 })).toBe("47.0, -122.3");
  });
});

it("shows a payload with line breaks, and changes no character of it", () => {
  const text = '{"a":5.0,"b":[1e2,{}],"c":"\\u00e9, {\\"x\\"} [y]"}';
  const shown = withLineBreaks(text);
  expect(shown).toContain('{\n  "a":5.0,\n  "b":[\n    1e2,');
  expect(shown).toContain('"c":"\\u00e9, {\\"x\\"} [y]"');
  expect(shown.replace(/\n */g, "")).toBe(text);
});

describe("the requests of a question", () => {
  const sent = { code: null, sent_at: "2026-12-24T00:00:00Z" };
  const stopped = { code: null, sent_at: null };
  const unknown = { code: "model_outcome_unknown", sent_at: null };

  it.each([
    [[], "No request left BunnyUI."],
    [[stopped], "No request left BunnyUI."],
    [[sent, stopped], "1 request. "],
    [[sent, sent], "2 requests. "],
    [[sent, stopped, unknown], "2 requests, of which 1 may not have left. "],
  ])("counts only those that left or may have left", (turns, text) => {
    expect(sentText(turns)).toMatch(new RegExp(`^${text}`));
    expect(sentOnly(turns)).not.toContain(stopped);
  });
});

describe("the key at OpenRouter", () => {
  it("asks for a key only when another one helps", () => {
    expect(keyState()).toMatchObject({ stored: false, needed: true });
    expect(keyState("refused")).toMatchObject({ stored: true, needed: true });
    for (const state of ["unchecked", "usable", "exhausted", "unreachable"])
      expect(keyState(state), state).toMatchObject({
        stored: true,
        needed: false,
      });
    expect(keyState("usable").problem).toBe("");
    expect(keyState("a_future_state").label).toBe("A future state");
  });

  it("keeps the other settings when one changes", () => {
    expect(
      providerInput({
        revision: 4,
        enabled: true,
        model: "example/model",
        budgets: { run: 1, day: 2, month: 3 },
      } as Parameters<typeof providerInput>[0]),
    ).toEqual({
      revision: 4,
      enabled: true,
      model: "example/model",
      run_limit: 1,
      day_limit: 2,
      month_limit: 3,
    });
  });
});
