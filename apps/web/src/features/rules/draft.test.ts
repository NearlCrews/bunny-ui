import { describe, expect, it } from "vitest";
import { localTimeZone } from "../../shared/format";
import type { RuleCondition, RuleDefinition } from "../../shared/rules-api";
import { IMPERIAL, METRIC } from "../../shared/units";
import {
  complete,
  defaultAction,
  defaultCondition,
  defaultTrigger,
  draftFrom,
  duration,
  durationUnit,
  estimateText,
  isEdited,
  levels,
  preferredNetwork,
  previewSamples,
  reconcile,
  shownUnit,
  storedDraft,
  transmits,
} from "./draft";

const definition = (name = "Fictional rule"): RuleDefinition => ({
  ...draftFrom(null, "network-one").definition,
  name,
});

describe("rule drafts", () => {
  it("limits a new empty rule and leaves old rules unlimited", () => {
    expect(draftFrom(null, "network-one").definition.policy).toMatchObject({
      max_runs: 6,
      max_runs_window_seconds: 3600,
    });
    const { policy: _policy, ...old } = definition();
    expect(storedDraft(old, 1).definition.policy).toMatchObject({
      max_runs: 0,
      max_runs_window_seconds: 86_400,
    });
  });
  it("starts a template on the chosen network and in the local time zone", () => {
    const draft = draftFrom(
      {
        id: "nightly",
        name: "Nightly",
        summary: "",
        definition: {
          ...definition(),
          trigger: { kind: "clock", at: "03:00", timezone: "UTC", days: [0] },
        },
      },
      "network-two",
    );
    expect(draft.definition.scope.network_id).toBe("network-two");
    expect(draft.definition.trigger).toMatchObject({
      timezone: localTimeZone(),
    });
    expect(draft.origin).toBe("template");
    expect(isEdited(draft)).toBe(true);
  });

  it("follows the stored draft until a person edits it", () => {
    const first = storedDraft(definition(), 1);
    const next = reconcile(first, definition("Renamed elsewhere"), 2);
    expect(next.conflict).toBe(false);
    expect(next.draft.definition.name).toBe("Renamed elsewhere");
  });

  it("keeps edits when only the state of the rule changed", () => {
    const draft = storedDraft(definition(), 1);
    draft.definition.name = "My edit";
    const next = reconcile(draft, definition(), 2);
    expect(next).toMatchObject({ conflict: false, draft: { revision: 2 } });
    expect(next.draft.definition.name).toBe("My edit");
  });

  it("adopts a stored draft that equals the edits, however it is written", () => {
    const draft = storedDraft(definition(), 1);
    draft.definition.name = "My edit";
    draft.definition.conditions.items.push(defaultCondition("node_watched"));
    const saved = structuredClone(draft.definition);
    saved.conditions.items = [
      { text: null, flag: true, operator: "is", field: "node_watched" },
    ].map((item) => ({ ...item, kind: "compare" }) as RuleCondition);
    const next = reconcile(draft, saved, 2);
    expect(next).toMatchObject({ conflict: false, draft: { revision: 2 } });
    expect(isEdited(next.draft)).toBe(false);
  });

  it("reports a conflict instead of overwriting either draft", () => {
    const draft = storedDraft(definition(), 1);
    draft.definition.name = "My edit";
    const next = reconcile(draft, definition("Their edit"), 2);
    expect(next.conflict).toBe(true);
    expect(next.draft.definition.name).toBe("My edit");
    expect(next.draft.revision).toBe(1);
  });

  it("fills in every optional part of a hand-written definition", () => {
    const written = {
      name: "Written",
      scope: { network_id: "network-one" },
      trigger: defaultTrigger("interval"),
      conditions: { kind: "group", match: "all", items: [] },
      actions: [
        {
          kind: "request",
          operation: "traceroute",
          target: { select: "watched" },
        },
      ],
      policy: { max_targets: 3 },
    } as RuleDefinition;
    expect(complete(written)).toMatchObject({
      version: 1,
      scope: { source_ids: [] },
      actions: [
        { channel_index: 0, hop_limit: null, target: { node_ids: [] } },
      ],
      policy: { max_targets: 3, max_attempts: 1, cooldown_scope: "rule" },
    });
  });

  it("targets the node of the event only when the event has one", () => {
    expect(defaultAction("request", "message")).toMatchObject({
      target: { select: "trigger_node" },
    });
    expect(defaultAction("request", "interval")).toMatchObject({
      target: { select: "watched" },
    });
  });

  it("gives every condition a complete starting value", () => {
    expect(defaultCondition("node_watched")).toMatchObject({ flag: true });
    expect(defaultCondition("metric")).toMatchObject({
      metric: "battery_level",
      max_age_seconds: 86_400,
    });
  });
});

describe("shown values", () => {
  it("converts measurements only for display", () => {
    expect(shownUnit("1", METRIC).toShown(0.2)).toBe(20);
    expect(shownUnit("1", METRIC).toStored(20)).toBe(0.2);
    expect(shownUnit("K", METRIC).toShown(293.15)).toBe(20);
    expect(shownUnit("K", METRIC).toStored(20)).toBe(293.15);
    expect(shownUnit("Pa", METRIC).toStored(1013.25)).toBe(101_325);
    expect(shownUnit("V", METRIC).toShown(3.7)).toBe(3.7);
  });

  it("keeps every number that a person types in the chosen units", () => {
    for (const units of [METRIC, IMPERIAL])
      for (const [unit, values] of [
        ["K", [-40, -0.5, 0, 0.1, 33, 98.6]],
        ["Pa", [29.92, 30, 1013.25]],
      ] as const) {
        const { toShown, toStored } = shownUnit(unit, units);
        for (const value of values)
          expect(String(toShown(toStored(value)))).toBe(String(value));
      }
    expect(shownUnit("K", IMPERIAL)).toMatchObject({ symbol: "°F" });
    expect(shownUnit("K", IMPERIAL).toStored(32)).toBe(273.15);
    expect(shownUnit("Pa", IMPERIAL).symbol).toBe("inHg");
    expect(shownUnit("V", IMPERIAL).toStored(3.7)).toBe(3.7);
  });

  it("shows a time in its largest whole unit", () => {
    expect(durationUnit(90)).toBe(1);
    expect(duration(86_400)).toBe("1 day");
    expect(duration(5400)).toBe("90 minutes");
    expect(duration(0)).toBe("0 seconds");
  });
});

describe("the estimate of a rule", () => {
  const check = (sends: number, airtime_ms = 9600) =>
    ({
      estimate: { sends, airtime_ms, daily_budget_ms: 432000 },
    }) as Parameters<typeof estimateText>[0];

  it("shows the share of the daily airtime limit", () => {
    expect(estimateText(check(6))).toEqual({
      sends: "At most 6 a day",
      airtime: "About 2% of your daily airtime limit (9.6 s of 432 s)",
    });
    expect(estimateText(check(1, 30))?.airtime).toBe(
      "Less than 1% of your daily airtime limit",
    );
    expect(estimateText(check(0))).toBeNull();
    expect(estimateText(null)).toBeNull();
  });
});

describe("preview samples", () => {
  const input = { nodeId: "node-one", sourceId: "radio-one", text: "ping" };

  it("shows duplicates, stored copies, and the cooldown of a message rule", () => {
    const value = definition();
    if (value.policy) value.policy.cooldown_seconds = 60;
    const samples = previewSamples(value, input);
    expect(samples.map((item) => [item.packet_id, item.after_seconds])).toEqual(
      [
        [1, 0],
        [1, 1],
        [2, 2],
        [3, 10],
        [4, 120],
      ],
    );
    expect(samples[2]?.ingest_class).toBe("retained");
    expect(samples[0]?.receptions?.[0]?.source_id).toBe("radio-one");
  });

  it("lets the service choose the times of a schedule", () => {
    const value = { ...definition(), trigger: defaultTrigger("interval") };
    expect(previewSamples(value, input)).toEqual([]);
  });

  it("never sends message text for another event", () => {
    const value = { ...definition(), trigger: defaultTrigger("freshness") };
    for (const sample of previewSamples(value, input))
      expect(sample.text).toBeUndefined();
  });
});

describe("condition levels", () => {
  const leaf = defaultCondition("hops_away");
  const group = (...items: RuleCondition[]): RuleCondition => ({
    kind: "group",
    match: "all",
    items,
  });
  it.each<[string, RuleCondition, number]>([
    ["one condition", leaf, 1],
    ["a negated condition", { kind: "not", item: leaf }, 2],
    ["an empty group, which needs room for a condition", group(), 2],
    ["a group", group(leaf, { kind: "not", item: leaf }), 3],
    ["a negated group", { kind: "not", item: group(group(leaf)) }, 4],
  ])("counts %s as the service does", (_name, item, count) => {
    expect(levels(item)).toBe(count);
  });

  it("finds a transmission in the actions of the draft", () => {
    const draft = definition();
    expect(transmits(draft)).toBe(false);
    for (const kind of ["request", "tapback", "reply"])
      expect(
        transmits({ ...draft, actions: [defaultAction(kind, "message")] }),
      ).toBe(true);
  });
});

describe("choosing a mesh group", () => {
  const networks = [
    { id: "one", name: "One", protocol: "meshtastic" },
    { id: "two", name: "Two", protocol: "meshtastic" },
    { id: "three", name: "Three", protocol: "meshcore" },
  ];
  const radios = [{ id: "direct", network_id: "two", hop_limit: 3 }];
  it("selects only the sole eligible or uniquely connected group", () => {
    const rule = draftFrom(null, "").definition;
    expect(preferredNetwork(rule, networks, [])).toBe("");
    expect(preferredNetwork(rule, networks, radios)).toBe("two");
    expect(preferredNetwork(rule, networks.slice(1), [])).toBe("two");
    expect(preferredNetwork(rule, networks.slice(2), [])).toBe("");
    rule.trigger = defaultTrigger("interval");
    expect(preferredNetwork(rule, networks.slice(2), [])).toBe("three");
    rule.actions = [defaultAction("request", "interval")];
    expect(preferredNetwork(rule, networks.slice(2), [])).toBe("");
    rule.scope.network_id = "saved";
    expect(preferredNetwork(rule, networks, radios)).toBe("saved");
  });
});
