import type {
  QuestionInput,
  RunScope,
  Subject,
} from "../../shared/analysis-api";
import type {
  AnalysisSession,
  NamedNode,
  QuestionScope,
  SelectOnMap,
  WorkspaceSource,
  WorkspaceView,
} from "../../shared/analysis-session";
import {
  connectionLabel,
  dateTime,
  evidenceLabel,
  protocolName,
} from "../../shared/format";
import type { Names } from "./labels";

const DAY = 86_400_000;
/** The element ID of the period field. A page has one scope bar. */
export const PERIOD_ID = "analysis-period";

/** A view with its own range starts with that range. Another view starts with one day. */
export const scopeOf = (view: WorkspaceView): QuestionScope => ({
  view,
  days: view.range ? 0 : 1,
});

/** How many days a scope covers. */
export function daysOf({ days, view: { range } }: QuestionScope): number {
  return days || !range ? days : lengthOf(range);
}
const lengthOf = (range: { since: string; until: string }): number =>
  (new Date(range.until).valueOf() - new Date(range.since).valueOf()) / DAY;

export function viewOf(source: WorkspaceSource): WorkspaceView {
  const { node, link, range, paused, nodeName, sources } = source;
  const named = (id: string): NamedNode => ({ id, name: nodeName(id) });
  // The range has its own field, because a live view moves it with each result.
  const filters = Object.fromEntries(
    Object.entries(source.filters)
      .filter(([key]) => key !== "since" && key !== "until")
      .map(([key, value]) => [key, String(value)]),
  );
  return {
    filters,
    sourceName: sources.find((item) => item.id === filters.source)?.name,
    node: node && { id: node.id, name: node.name },
    link: link && {
      transmitter: named(link.transmitter),
      receiver: named(link.receiver),
    },
    range: range && { since: range.since, until: range.until },
    paused,
  };
}

const NOT_SHOWN = {
  node: "This radio is outside the time and the filters of the map.",
  link: "This link is outside the time and the filters of the map.",
};
/** A page has only a limited list of nodes and links, and no filters. */
export const NOT_LISTED = {
  node: "BunnyUI cannot show this radio here. Search for it in All radios.",
  link: "BunnyUI cannot show this link here. Search for one of its radios in All radios.",
};

/** Select what a calculated fact is about, and say what happened. */
export function reveal(
  { nodes, links }: Pick<WorkspaceSource, "nodes" | "links">,
  { node_id, transmitter, receiver, evidence }: Subject,
  onselect: SelectOnMap,
  missing = NOT_SHOWN,
): string {
  const kind = transmitter ? "link" : "node";
  const matching = links.filter(
    (item) => item.transmitter === transmitter && item.receiver === receiver,
  );
  const found = transmitter
    ? // The same direction can have several kinds of evidence.
      (matching.find((item) => item.evidence === evidence) ?? matching[0])
    : nodes.find((item) => item.id === node_id);
  if (!found) return missing[kind];
  onselect(kind, found.id);
  return `Selected on the map: the ${kind === "node" ? "radio" : kind}.`;
}

export const emptyView = (): WorkspaceView => ({
  filters: {},
  node: null,
  link: null,
  range: null,
  paused: false,
});

export const periods = (
  view: WorkspaceView,
): Array<{ days: number; label: string }> => [
  ...(view.range ? [{ days: 0, label: "The time of the map view" }] : []),
  { days: 1, label: "Last 24 hours" },
  { days: 7, label: "Last 7 days" },
  { days: 30, label: "Last 30 days" },
];

const lastDays = (days: number, now: string) => ({
  since: new Date(new Date(now).valueOf() - days * DAY).toISOString(),
  until: now,
});

/**
 * Count the period back from the clock of the records. The replay stands still, and the clock
 * of this computer can be wrong. Null stands for the last day that has records.
 */
export function windowOf(
  scope: QuestionScope,
  now: string,
): { since: string; until: string } | null {
  if (scope.days === 0) return scope.view.range;
  if (scope.days === 1) return null;
  return lastDays(scope.days, now);
}

const FILTERS = [
  "protocol",
  "network",
  "source",
  "connection",
  "evidence",
  "search",
  "watched",
  "node",
] as const;

/** The filters in use. A selected node replaces the node filter. */
function filtersOf(view: WorkspaceView): Array<[string, string]> {
  return FILTERS.flatMap((key): Array<[string, string]> => {
    const value =
      key === "node" && view.node ? view.node.id : view.filters[key]?.trim();
    return value ? [[key, value]] : [];
  });
}

/** Two views are equal when a question about them would be equal. */
export const viewKey = (view: WorkspaceView): string =>
  JSON.stringify([
    filtersOf(view),
    view.link?.transmitter.id,
    view.link?.receiver.id,
    view.range,
  ]);

/** The words between the brackets of a scope, such as "Lake Relay" or "Every radio". */
export function subjectOf(view: WorkspaceView): string {
  if (view.link)
    return `${view.link.transmitter.name} → ${view.link.receiver.name}`;
  if (view.node) return view.node.name;
  return filtersOf(view).length ? "The radios in your filters" : "Every radio";
}

export function filterNotes(
  filters: Record<string, unknown>,
  sourceName?: string,
): string[] {
  const text = (key: string): string => {
    const value = filters[key];
    return typeof value === "string" ? value.trim() : "";
  };
  const watched = String(filters.watched ?? "");
  return [
    text("search") && `Search: ${text("search")}`,
    text("protocol") && protocolName(text("protocol")),
    text("evidence") && evidenceLabel(text("evidence")),
    text("network") && `Network: ${text("network")}`,
    text("source") && `Connection: ${sourceName ?? text("source")}`,
    text("connection") && connectionLabel(text("connection")),
    watched === "true" && "Watched radios",
    watched === "false" && "Radios that are not watched",
  ].filter((note): note is string => Boolean(note));
}

export function calculationQuery(
  scope: QuestionScope,
  now: string,
): URLSearchParams {
  // Without a period, some calculations would choose a longer one than the person did.
  const window = windowOf(scope, now) ?? lastDays(scope.days, now);
  return new URLSearchParams([
    ...filtersOf(scope.view),
    ...Object.entries(window),
  ]);
}

export function questionOf(
  session: AnalysisSession,
  scope: QuestionScope,
  now: string,
  keep: boolean,
): QuestionInput {
  const { link } = scope.view;
  const { watched, ...filters } = Object.fromEntries(filtersOf(scope.view));
  return {
    question: session.text,
    thread_id: session.threadId,
    keep_scope: keep,
    window: keep ? null : windowOf(scope, now),
    filters: keep
      ? {}
      : ({
          ...filters,
          ...(watched ? { watched: watched === "true" } : {}),
        } as QuestionInput["filters"]),
    transmitter: keep ? null : (link?.transmitter.id ?? null),
    receiver: keep ? null : (link?.receiver.id ?? null),
  };
}

/** Describe the fixed scope of a question that was already asked. */
export function askedAbout(scope: RunScope, names: Names): string {
  if (scope.transmitter && scope.receiver)
    return `${names(scope.transmitter)} → ${names(scope.receiver)}`;
  if (scope.filters?.node) return names(scope.filters.node);
  return filterNotes({ ...scope.filters }).length
    ? "The radios in your filters"
    : "Every radio";
}

export const period = (window: { since: string; until: string }): string =>
  `${dateTime(window.since)} to ${dateTime(window.until)}`;

export interface Suggestion {
  text: string;
  scope: QuestionScope;
}

/** What a person can ask with one press. Each question brings the records that it needs. */
export function suggestions(
  scope: QuestionScope,
  look: WorkspaceSource["look"],
): Suggestion[] {
  const { link, node } = scope.view;
  if (link)
    return [
      "How did this link change?",
      "Could the weather explain this link?",
      "Is this link weaker than before?",
    ].map((text) => ({ text, scope: { ...scope, days: scope.days && 7 } }));
  if (node)
    return [
      `What changed for ${node.name}?`,
      `Which radios hear ${node.name}?`,
      `When does ${node.name} usually send?`,
    ].map((text) => ({ text, scope }));
  return [
    look
      ? {
          text: lookQuestion(look),
          scope: {
            view: { ...emptyView(), node: { id: look.id, name: look.name } },
            days: 7,
          },
        }
      : { text: "Which links got weaker this week?", scope: over(scope, 7) },
    { text: "Which radio hears the most?", scope },
    { text: "What changed in the last 24 hours?", scope: over(scope, 1) },
  ];
}
const over = (scope: QuestionScope, days: number): QuestionScope => ({
  ...scope,
  days,
});
function lookQuestion({ name, text }: NamedNode & { text: string }): string {
  if (/^(Quiet|Not heard)/.test(text)) return `Why is ${name} quiet?`;
  return /battery/i.test(text)
    ? `Why is the battery of ${name} low?`
    : `What changed for ${name}?`;
}

const DAYS = [30, 7, 1];

/** Start again from the scope of an earlier question, but with new records. */
export function viewOfRun(scope: RunScope, names: Names): QuestionScope {
  const named = (id: string) => ({ id, name: names(id) });
  const { node, ...filters } = scope.filters ?? {};
  const length = lengthOf(scope.window);
  return {
    view: {
      filters: Object.fromEntries(
        Object.entries(filters).flatMap(([key, value]) =>
          value == null || value === "" ? [] : [[key, String(value)]],
        ),
      ),
      sourceName: filters.source ? names(filters.source) : undefined,
      node: node ? named(node) : null,
      link:
        scope.transmitter && scope.receiver
          ? {
              transmitter: named(scope.transmitter),
              receiver: named(scope.receiver),
            }
          : null,
      range: null,
      paused: false,
    },
    days: DAYS.find((days) => length > days * 0.99) ?? 1,
  };
}

/** Narrow a scope to the node or the link of one value. */
export function narrowed(
  scope: QuestionScope,
  subject: Subject,
  names: Names,
): QuestionScope {
  const named = (id: string): NamedNode => ({ id, name: names(id) });
  const { transmitter, receiver, node_id } = subject;
  const link =
    transmitter && receiver
      ? { transmitter: named(transmitter), receiver: named(receiver) }
      : null;
  return {
    ...scope,
    view: {
      ...scope.view,
      node: !link && node_id ? named(node_id) : null,
      link,
    },
  };
}
