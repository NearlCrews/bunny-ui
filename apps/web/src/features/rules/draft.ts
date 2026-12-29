import { localTimeZone } from "../../shared/format";
import type {
  Comparison,
  PreviewSampleInput,
  RuleAction,
  RuleCatalog,
  RuleCheck,
  RuleCondition,
  RuleDefinition,
  RuleTemplate,
  RuleTrigger,
} from "../../shared/rules-api";
import type { Network } from "../../shared/sources-api";
import { measureOf, type Units } from "../../shared/units";

/** Unsaved work on one rule. The application keeps it while other pages are open. */
export interface RuleDraft {
  definition: RuleDefinition;
  /** The stored draft that these edits started from. */
  base: string;
  /** Null for a rule that was never saved. */
  revision: number | null;
  origin: "custom" | "template";
}

export type RuleDrafts = Record<string, RuleDraft>;

/** A template that another page proposes for a new rule. */
export interface RuleSuggestion {
  template: string;
  nodeId: string | null;
}

/** The route segment of a rule that has no ID yet. */
export const NEW_RULE = "new";

/** Null follows the stored value. An empty string is an unfinished input. */
export const newBudgetForm = () => ({
  open: false,
  radio: null as number | "" | null,
  network: null as number | "" | null,
});
export type BudgetForm = ReturnType<typeof newBudgetForm>;

const MINUTE = 60;
const HOUR = 3600;
const DAY = 86_400;

const NODE_KINDS = new Set([
  "message",
  "node_first_heard",
  "neighbor_first_reported",
  "freshness",
  "threshold",
  "command_outcome",
]);

export const concernsNode = (kind: string | undefined): boolean =>
  NODE_KINDS.has(kind ?? "");

export const isSchedule = (kind: string | undefined): boolean =>
  kind === "interval" || kind === "clock";

const defaultPolicy = (): Required<NonNullable<RuleDefinition["policy"]>> => ({
  allow_mqtt_input: false,
  cooldown_scope: "rule",
  cooldown_seconds: 0,
  max_attempts: 1,
  max_responders: 1,
  max_runs: 0,
  max_runs_window_seconds: DAY,
  max_targets: 1,
  priority: 5,
  retry_delay_seconds: 900,
});

export function defaultTrigger(kind: string): RuleTrigger {
  switch (kind) {
    case "interval":
      return { kind, every_seconds: HOUR };
    case "clock":
      return {
        kind,
        at: "08:00",
        timezone: localTimeZone(),
        days: [0, 1, 2, 3, 4, 5, 6],
      };
    case "node_first_heard":
    case "neighbor_first_reported":
      return { kind };
    case "freshness":
      return { kind, change: "silent", after_seconds: DAY };
    case "threshold":
      return {
        kind,
        metric: "battery_level",
        direction: "below",
        value: 0.2,
        clear_value: 0.3,
      };
    case "source_health":
      return { kind, change: "stopped", for_seconds: 10 * MINUTE };
    case "command_outcome":
      return { kind, operations: [], outcomes: ["no_response"] };
    default:
      return { kind: "message", channels: [0] };
  }
}

export function defaultCondition(field: string): Comparison {
  const base = { kind: "compare", field } as Pick<Comparison, "kind" | "field">;
  switch (field) {
    case "message_text":
      return { ...base, operator: "matches", text: "" };
    case "node":
      return { ...base, operator: "is_one_of", node_ids: [] };
    case "node_own":
    case "node_watched":
    case "via_mqtt":
      return { ...base, operator: "is", flag: true };
    case "local_time":
      return {
        ...base,
        operator: "between",
        start: "08:00",
        end: "20:00",
        timezone: localTimeZone(),
      };
    case "metric":
      return {
        ...base,
        operator: "less_than",
        metric: "battery_level",
        number: 0.2,
        max_age_seconds: DAY,
      };
    case "last_heard_seconds":
      return { ...base, operator: "at_most", number: HOUR };
    default:
      return { ...base, operator: "at_least", number: 0 };
  }
}

export function defaultAction(kind: string, trigger: string): RuleAction {
  switch (kind) {
    case "tapback":
      return { kind, emoji: "👍" };
    case "reply":
      return { kind, text: "" };
    case "request":
      return {
        kind,
        operation: "traceroute",
        target: {
          select: concernsNode(trigger) ? "trigger_node" : "watched",
          node_ids: [],
          heard_within_seconds: DAY,
        },
        channel_index: 0,
        hop_limit: null,
      };
    case "watch":
      return { kind, watched: true };
    default:
      return { kind: "notify", title: "", severity: "info" };
  }
}

/** Fill in what a hand-written definition may omit, so that every field can be edited. */
export function complete(definition: RuleDefinition): RuleDefinition {
  return {
    ...definition,
    version: definition.version ?? 1,
    scope: {
      ...definition.scope,
      source_ids: definition.scope.source_ids ?? [],
    },
    actions: definition.actions.map((action) =>
      action.kind === "request"
        ? {
            ...action,
            channel_index: action.channel_index ?? 0,
            hop_limit: action.hop_limit ?? null,
            target: {
              ...action.target,
              node_ids: action.target.node_ids ?? [],
              heard_within_seconds: action.target.heard_within_seconds ?? DAY,
            },
          }
        : action,
    ),
    policy: { ...defaultPolicy(), ...definition.policy },
  };
}

/** Prefer an unambiguous mesh, never a different one in place of a saved selection. */
export function preferredNetwork(
  definition: RuleDefinition,
  networks: readonly Network[],
  radios: RuleCatalog["radios"],
): string {
  if (definition.scope.network_id) return definition.scope.network_id;
  const needsMeshtastic =
    transmits(definition) ||
    [
      "message",
      "node_first_heard",
      "neighbor_first_reported",
      "freshness",
      "threshold",
    ].includes(definition.trigger.kind ?? "");
  const eligible = networks.filter(
    (network) => !needsMeshtastic || network.protocol !== "meshcore",
  );
  if (eligible.length === 1) return eligible[0]?.id ?? "";
  const connected = eligible.filter((network) =>
    radios?.some((radio) => radio.network_id === network.id),
  );
  return connected.length === 1 ? (connected[0]?.id ?? "") : "";
}

/** A template names no network, and its times follow the person who uses it. */
export function draftFrom(
  template: RuleTemplate | null,
  networkId: string,
  nodeId: string | null = null,
): RuleDraft {
  const definition: RuleDefinition = template
    ? structuredClone(template.definition)
    : {
        version: 1,
        name: "",
        scope: { network_id: "", source_ids: [] },
        trigger: defaultTrigger("message"),
        conditions: { kind: "group", match: "all", items: [] },
        actions: [defaultAction("notify", "message")],
        policy: { max_runs: 6, max_runs_window_seconds: HOUR },
      };
  definition.scope.network_id = networkId;
  if (definition.trigger.kind === "clock")
    definition.trigger.timezone = localTimeZone();
  const condition = definition.conditions;
  if (nodeId && concernsNode(definition.trigger.kind))
    definition.conditions = {
      kind: "group",
      match: "all",
      items: [
        ...(condition?.kind === "group" && condition.match === "all"
          ? (condition.items ?? [])
          : condition
            ? [condition]
            : []),
        { ...defaultCondition("node"), node_ids: [nodeId] },
      ],
    };
  return {
    definition: complete(definition),
    base: "",
    revision: null,
    origin: template ? "template" : "custom",
  };
}

/** Text that is equal for equal rules: key order and empty optional values do not count. */
const canonical = (definition: RuleDefinition): string =>
  JSON.stringify(definition, (_key, value: unknown) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(
          Object.entries(value)
            .filter(([, item]) => item !== null)
            .sort(([left], [right]) => (left < right ? -1 : 1)),
        )
      : value,
  );

export const storedDraft = (
  definition: RuleDefinition,
  revision: number,
): RuleDraft => ({
  definition: complete(structuredClone(definition)),
  base: canonical(complete(definition)),
  revision,
  origin: "custom",
});

export const isEdited = (draft: RuleDraft): boolean =>
  canonical(draft.definition) !== draft.base;

/**
 * Combine kept edits with the rule that the service returned. Pausing or enabling the
 * rule elsewhere changes only its revision. A different stored draft is a conflict.
 */
export function reconcile(
  draft: RuleDraft | undefined,
  definition: RuleDefinition,
  revision: number,
): { draft: RuleDraft; conflict: boolean } {
  const stored = storedDraft(definition, revision);
  if (!draft || !isEdited(draft) || canonical(draft.definition) === stored.base)
    return { draft: stored, conflict: false };
  if (draft.base === stored.base)
    return { draft: { ...draft, revision }, conflict: false };
  return { draft, conflict: true };
}

/** Say why a field cannot be used with this event, or return an empty string. */
export function fieldBlock(
  field: string,
  trigger: string,
  catalog: RuleCatalog,
): string {
  if (field === "local_time") return "";
  const option = catalog.fields.find((item) => item.field === field);
  if (option?.needs_message && trigger !== "message") return "messages only";
  return concernsNode(trigger) ? "" : "needs a radio";
}

export function actionBlock(kind: string, trigger: string): string {
  if (kind === "tapback" || kind === "reply")
    return trigger === "message" ? "" : "messages only";
  return kind === "watch" && !concernsNode(trigger) ? "needs a radio" : "";
}

/** The active version can differ from the draft, so the draft itself decides this. */
export const transmits = (definition: RuleDefinition): boolean =>
  definition.actions.some(({ kind }) =>
    ["request", "tapback", "reply"].includes(kind ?? ""),
  );

/**
 * The levels that the service counts below and including this condition. A negation is a
 * level of its own, and a group keeps room for one condition.
 */
export function levels(item: RuleCondition): number {
  if (negated(item)) return 1 + levels(item.item);
  return item.kind === "group" ? 1 + Math.max(1, ...item.items.map(levels)) : 1;
}

/** Replace, wrap, or unwrap one condition without changing its neighbors. */
export const negated = (
  item: RuleCondition,
): item is Extract<RuleCondition, { kind?: "not" }> => item.kind === "not";

export interface ShownUnit {
  symbol: string;
  toShown: (value: number) => number;
  toStored: (value: number) => number;
}

const rounded = (value: number): number => Number(value.toFixed(6));
const scaled = (symbol: string, factor: number): ShownUnit => ({
  symbol,
  toShown: (value) => rounded(value / factor),
  toStored: (value) => rounded(value * factor),
});

const shownUnits: Record<string, ShownUnit> = {
  "1": scaled("%", 0.01),
  s: scaled("hours", HOUR),
};

/** Measurements are stored in SI units and ratios, and shown in familiar ones. */
export function shownUnit(unit: string, units: Units): ShownUnit {
  const measure = measureOf(unit, units);
  if (!measure) return shownUnits[unit] ?? scaled(unit, 1);
  return {
    symbol: measure.symbol,
    // Fewer digits than the stored value, so that a typed 33 °F stays 33.
    toShown: (value) => Number(measure.toShown(value).toFixed(4)),
    toStored: (value) => rounded(measure.toStored(value)),
  };
}

export const durationUnits = [
  { seconds: DAY, label: "days" },
  { seconds: HOUR, label: "hours" },
  { seconds: MINUTE, label: "minutes" },
  { seconds: 1, label: "seconds" },
];

/** The largest unit that shows this time as a whole number. */
export const durationUnit = (seconds: number): number =>
  durationUnits.find((unit) => seconds > 0 && seconds % unit.seconds === 0)
    ?.seconds ?? 1;

export function duration(seconds: number): string {
  const unit = durationUnit(seconds);
  const name = durationUnits.find((item) => item.seconds === unit)?.label ?? "";
  const count = seconds / unit;
  return `${count} ${count === 1 ? name.slice(0, -1) : name}`;
}

export const airtime = (milliseconds: number): string =>
  `${Number((milliseconds / 1000).toFixed(1))} s`;

/** The estimate uses the daily allowance for the actual set of radios. */
export function estimateText(check: RuleCheck | null) {
  if (!check?.estimate.sends) return null;
  const { sends, airtime_ms, daily_budget_ms } = check.estimate;
  const share = (100 * airtime_ms) / daily_budget_ms;
  return {
    sends: `At most ${sends} a day`,
    airtime:
      share < 1
        ? "Less than 1% of your daily airtime limit"
        : `About ${Math.round(share)}% of your daily airtime limit (${airtime(airtime_ms)} of ${airtime(daily_budget_ms)})`,
  };
}

/**
 * Build the events that show how a rule behaves: a first one, everything that must not
 * count again, and what happens while its cooldown is active and after it ends.
 */
export function previewSamples(
  definition: RuleDefinition,
  input: { nodeId: string; sourceId: string; text: string },
): PreviewSampleInput[] {
  const { trigger, policy } = definition;
  if (isSchedule(trigger.kind)) return [];
  const message = trigger.kind === "message";
  const sample = (
    label: string,
    after_seconds: number,
    packet_id: number,
    changes: PreviewSampleInput = {},
  ): PreviewSampleInput => ({
    label,
    after_seconds,
    packet_id,
    node_id: input.nodeId || null,
    source_id: message ? null : input.sourceId || null,
    ...(message
      ? {
          text: input.text,
          receptions: [
            {
              source_id: input.sourceId || "unknown",
              channel_index: trigger.channels[0] ?? 0,
              hops_away: 1,
              snr_db: 5,
              rssi_dbm: -90,
            },
          ],
        }
      : {}),
    ...changes,
  });
  const cooldown = policy?.cooldown_seconds ?? 0;
  const later = Math.min(cooldown + 60, DAY);
  const samples = message
    ? [
        sample("A message arrives", 0, 1),
        sample("Another connection hears the same message", 1, 1),
        sample("A broker sends a stored copy", 2, 2, {
          ingest_class: "retained",
        }),
        sample("The same person writes again", 10, 3),
      ]
    : [
        sample("The event happens", 0, 1),
        sample("The same event is reported again", 1, 1),
        sample("It happens again soon", 10, 2),
      ];
  return [
    ...samples,
    sample(`It happens again after ${duration(later)}`, later, 4),
  ];
}
