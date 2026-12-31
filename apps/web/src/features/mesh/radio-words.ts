import { lineStrength } from "../../rendering/link-signal";
import { isMqttHop, SMALL_MESH, settledLinks } from "../../rendering/scene";
import { longAgo, longSpan, secondsBetween } from "../../shared/age";
import type { AttentionItem } from "../../shared/rules-api";
import type { Workspace, WorkspaceLink, WorkspaceNode } from "./types";

export { longAgo, longSpan, secondsBetween, shortAgo } from "../../shared/age";

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const LOW_BATTERY_PERCENT = 20;
const BATTERY_AGE = DAY;
const QUIET_AFTER = 6 * HOUR;

/** Why a radio needs a look, and a value that says how much. */
export interface Look {
  text: string;
  value?: string;
  battery?: boolean;
}

/** A time of day stays true while nothing new arrives. */
export function clockTime(at: string, now: string): string {
  const date = new Date(at);
  return new Intl.DateTimeFormat("en-US", {
    ...(secondsBetween(at, now) < DAY
      ? {}
      : { month: "short", day: "numeric" }),
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

/** An age, or a time of day while nothing new can arrive. */
export const whenWords = (at: string, now: string, frozen: boolean): string =>
  frozen ? clockTime(at, now) : longAgo(at, now);

function strengthWord(snr: number | null | undefined): string {
  const band = lineStrength(snr);
  return band === "strong" ? ", strong" : band === "faint" ? ", weak" : "";
}

/** The signal of one hop, as the radio at its end received it. */
export const signalWords = (snr: number | null): string =>
  snr === null ? "signal unknown" : `signal ${snr} dB${strengthWord(snr)}`;

/** A way without any radio signal, so nobody could measure one. */
export const OVER_MQTT = "Over MQTT";

/** How the newest packets of a radio arrived. */
export function connectionWords(
  node: Pick<WorkspaceNode, "own_source_id" | "heard_via" | "heard_snr_db">,
): string {
  if (node.own_source_id) return "Your radio";
  if (node.heard_via === "direct")
    return `Heard directly${strengthWord(node.heard_snr_db)}`;
  // The last hop can also be unknown, so this does not claim a relay.
  if (node.heard_via === "indirect") return "Not heard directly";
  if (node.heard_via === "internet") return OVER_MQTT;
  return "Not heard lately";
}

/** What the list of the person's own radio says about a radio that sent nothing since. */
export function heardBefore(
  data: Pick<Workspace, "nodes" | "links" | "reference_time">,
  node: WorkspaceNode,
  frozen = false,
): string | null {
  if (node.heard_via || node.own_source_id) return null;
  const own = new Map(
    data.nodes
      .filter((item) => item.own_source_id)
      .map((item) => [item.id, item.name]),
  );
  const newest = settledLinks(data.links)
    .filter(
      (link) =>
        link.transmitter === node.id &&
        own.has(link.receiver) &&
        !isMqttHop(link),
    )
    .sort((a, b) => Date.parse(b.observed_at) - Date.parse(a.observed_at))[0];
  if (!newest) return null;
  const when = whenWords(newest.observed_at, data.reference_time, frozen);
  return `${own.get(newest.receiver)} heard it directly, ${when === "Just now" ? "just now" : when}`;
}

/** A radio reports its battery as a fraction, and people read a percentage. */
const percent = (level: number): number => Math.round(level * 100);

export function batteryWords(
  node: WorkspaceNode,
  now: string,
  frozen = false,
): string {
  const { battery } = node;
  if (!battery) return "Not reported";
  const words = battery.external_power
    ? "Plugged in"
    : battery.level === null
      ? "Not reported"
      : `${percent(battery.level)}%`;
  return secondsBetween(battery.observed_at, now) > BATTERY_AGE
    ? `${words}, ${(frozen ? clockTime : longAgo)(battery.observed_at, now)}`
    : words;
}

function lowBattery(node: WorkspaceNode, now: string): number | null {
  const { battery } = node;
  if (
    !battery ||
    battery.external_power ||
    battery.level === null ||
    percent(battery.level) >= LOW_BATTERY_PERCENT ||
    secondsBetween(battery.observed_at, now) > BATTERY_AGE
  )
    return null;
  return percent(battery.level);
}

/** A connection that starts or waits for its turn is not a lost one. */
const NOT_LOST = new Set([
  "connected",
  "subscribed",
  "limited",
  "connecting",
  "handshake",
  "capacity_wait",
  "unknown",
  "disabled",
  "simulated",
]);

export const isLostState = (state: string): boolean => !NOT_LOST.has(state);

/** The last receptions tell how quiet a radio is only in the usual, whole view. */
function seesAllRecent(
  data: Pick<Workspace, "range" | "default_range" | "filters">,
): boolean {
  const { source, connection, evidence } = data.filters;
  return (
    !(source || connection || evidence) &&
    data.range.since === data.default_range.since &&
    data.range.until === data.default_range.until
  );
}

/** Why a watched radio is too quiet, or nothing. */
function quietWords(node: WorkspaceNode, data: Looked): string {
  const { since, until } = data.range;
  if (!node.last_heard)
    return `Not heard in the last ${longSpan(secondsBetween(since, until))}`;
  const quiet = secondsBetween(node.last_heard, data.reference_time);
  return quiet > QUIET_AFTER ? `Quiet for ${longSpan(quiet)}` : "";
}

type Looked = Pick<
  Workspace,
  "nodes" | "sources" | "reference_time" | "range" | "default_range" | "filters"
>;

/**
 * The radios that need a look. The person's own radios and those that they watch
 * count in every mesh, the others only while the mesh is small.
 */
export function findLooks(
  data: Looked,
  alerts: readonly AttentionItem[] = [],
): Map<string, Look> {
  const now = data.reference_time;
  const stateOf = new Map(data.sources.map((item) => [item.id, item.state]));
  const alertOf = new Map(
    alerts.flatMap((item) => (item.node_id ? [[item.node_id, item]] : [])),
  );
  const small = isSmall(data);
  const recent = seesAllRecent(data);
  const looks = new Map<string, Look>();
  for (const node of data.nodes) {
    const source = node.own_source_id && stateOf.get(node.own_source_id);
    if (source && isLostState(source)) {
      looks.set(node.id, { text: "Disconnected" });
      continue;
    }
    const closest = Boolean(node.own_source_id) || node.watched;
    const level = closest || small ? lowBattery(node, now) : null;
    if (level !== null) {
      looks.set(node.id, {
        text: "Battery is low",
        value: `${level}%`,
        battery: true,
      });
      continue;
    }
    const alert = alertOf.get(node.id);
    if (alert) {
      looks.set(node.id, { text: alert.title });
      continue;
    }
    if (recent && node.watched && isListed(node)) {
      const text = quietWords(node, data);
      if (text) looks.set(node.id, { text });
    }
  }
  return looks;
}

/** A radio that the person can meet here. An end of a link alone is not one. */
export const isListed = (node: WorkspaceNode): boolean =>
  !node.own_source_id && !node.context_only;

export const isSmall = (data: Pick<Workspace, "nodes">): boolean =>
  data.nodes.filter(isListed).length <= SMALL_MESH;

function count(value: number, one: string, many: string): string {
  return `${value.toLocaleString("en-US")} ${value === 1 ? one : many}`;
}

/** What filters found also has the person's own radios. */
export const foundRadios = (data: Pick<Workspace, "nodes">): WorkspaceNode[] =>
  data.nodes.filter((node) => !node.context_only);

/** How many radios the server found, without the person's own ones. */
export function radiosTotal(data: Pick<Workspace, "nodes" | "statistics">) {
  const own = data.nodes.filter(
    (node) => node.own_source_id && !node.context_only,
  ).length;
  return Math.max(0, data.statistics.nodes - own);
}

export function radiosHeading(data: Workspace, filtered = false): string {
  if (filtered)
    return `${count(data.statistics.nodes, "radio", "radios")} found`;
  const total = radiosTotal(data);
  const nearby =
    isSmall(data) &&
    !data.bounds.nodes_truncated &&
    data.nodes.every((node) => node.heard_via !== "internet");
  return `${count(total, "radio", "radios")}${nearby ? " nearby" : ""}`;
}

/** One line under the heading, from the times and the batteries in the result. */
export function radiosSummary(
  data: Workspace,
  looks: ReadonlyMap<string, Look>,
  radios: readonly WorkspaceNode[] = data.nodes.filter(isListed),
): string {
  if (!radios.length) return "";
  const recent = radios.filter(
    (node) =>
      node.last_heard &&
      secondsBetween(node.last_heard, data.reference_time) < HOUR,
  ).length;
  const sentences = [
    recent && recent === radios.length
      ? recent === 1
        ? "Heard in the last hour."
        : "All heard in the last hour."
      : `${recent ? recent.toLocaleString("en-US") : "None"} heard in the last hour.`,
  ];
  if (data.bounds.nodes_truncated)
    sentences[0] = `The list has the first ${radios.length.toLocaleString("en-US")}.`;
  const batteries = [...looks.values()].filter((look) => look.battery).length;
  if (batteries)
    sentences.push(
      batteries === 1
        ? "One battery is low."
        : `${batteries} batteries are low.`,
    );
  return sentences.join(" ");
}

export function newestReception(data: Workspace): string | null {
  let newest: string | null = null;
  for (const { last_heard } of data.nodes)
    if (last_heard && (!newest || Date.parse(last_heard) > Date.parse(newest)))
      newest = last_heard;
  return newest;
}

export function matchesRadio(node: WorkspaceNode, text: string): boolean {
  const wanted = text.trim().toLowerCase();
  return [node.name, node.native_id ?? "", node.id].some((value) =>
    value.toLowerCase().includes(wanted),
  );
}

/** The most recent first. Equal times keep one order. */
export function byRecency(a: WorkspaceNode, b: WorkspaceNode): number {
  const time = (node: WorkspaceNode): number =>
    node.last_heard ? Date.parse(node.last_heard) : 0;
  return time(b) - time(a) || (a.id < b.id ? -1 : 1);
}

/**
 * What two radios know about each other. One direction can have several links,
 * one for each reporter, and the newest one says how it is now. A guess counts
 * only while nobody reported anything.
 */
export function pairLinks(
  links: readonly WorkspaceLink[],
  opened: WorkspaceLink,
): { link: WorkspaceLink; reverse: WorkspaceLink | null; latest: string } {
  const { transmitter, receiver } = opened;
  // The opened link can be missing from the newest result.
  const known = settledLinks(
    [...links, opened].filter(
      (item) =>
        !item.evidence.includes("inferred") &&
        (item.transmitter === transmitter
          ? item.receiver === receiver
          : item.transmitter === receiver && item.receiver === transmitter),
    ),
  );
  const newest = (from: string, to: string): WorkspaceLink | null =>
    known
      .filter((item) => item.transmitter === from && item.receiver === to)
      .reduce<WorkspaceLink | null>(
        (best, item) =>
          best && Date.parse(best.observed_at) >= Date.parse(item.observed_at)
            ? best
            : item,
        null,
      );
  const there = newest(transmitter, receiver);
  const back = newest(receiver, transmitter);
  const link = there ?? back ?? opened;
  const reverse = there && back;
  return {
    link,
    reverse,
    latest:
      reverse && Date.parse(reverse.observed_at) > Date.parse(link.observed_at)
        ? reverse.observed_at
        : link.observed_at,
  };
}

/** Who hears whom, only in the directions that were heard. No radio hears a hop over MQTT. */
export function lineSentence(
  link: WorkspaceLink,
  reverse: WorkspaceLink | null,
  name: (id: string) => string,
): string {
  const how = (snr: number | null): string => {
    const band = lineStrength(snr);
    return band === "strong"
      ? " well"
      : band === "faint"
        ? " only faintly"
        : "";
  };
  const from = name(link.transmitter);
  const to = name(link.receiver);
  if (isMqttHop(link))
    return `A route went ${reverse ? "between" : "from"} ${from} ${reverse ? "and" : "to"} ${to} over MQTT, not by radio.`;
  if (link.evidence.includes("inferred"))
    return `${to} probably hears ${from}. Nobody reported it.`;
  const there = how(link.snr_db);
  const isUnknown = (snr: number | null): boolean =>
    lineStrength(snr) === "unknown";
  if (!reverse)
    return `${to} hears ${from}${there}.${isUnknown(link.snr_db) ? " The signal is unknown." : ""}`;
  const back = how(reverse.snr_db);
  const heard =
    there === back
      ? `${from} and ${to} hear each other${there}.`
      : `${to} hears ${from}${there}. ${from} hears ${to}${back}.`;
  if (isUnknown(link.snr_db))
    return `${heard} The signal ${isUnknown(reverse.snr_db) ? "" : `from ${from} to ${to} `}is unknown.`;
  return isUnknown(reverse.snr_db)
    ? `${heard} The signal from ${to} to ${from} is unknown.`
    : heard;
}
