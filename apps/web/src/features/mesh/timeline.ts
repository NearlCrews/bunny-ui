import { formatDuration, pluralize } from "../../shared/format";
import { longSpan, secondsBetween } from "./radio-words";
import type { Workspace } from "./types";

type Bucket = Workspace["timeline"][number];
type Coverage = Workspace["coverage"][number];

const span = (item: { since: string; until: string }): string =>
  longSpan(secondsBetween(item.since, item.until));

/** The exact length of an interval, which is seldom a whole hour. */
const barLength = (item: Bucket): string =>
  formatDuration(secondsBetween(item.since, item.until));

export function coverageLabel(bucket: Bucket, coverage: Coverage[]): string {
  const overlapping = coverage.filter(
    (item) =>
      Date.parse(item.since) < Date.parse(bucket.until) &&
      Date.parse(item.until) > Date.parse(bucket.since),
  );
  if (overlapping.some((item) => item.state === "gap")) return "Gap";
  return overlapping.length &&
    overlapping.every((item) => item.state === "connected")
    ? "No gap recorded"
    : "Limited or unknown";
}

/** How much was heard, and when the most. Equal intervals name none. */
export function trafficSentence(
  data: Pick<Workspace, "range" | "default_range" | "statistics" | "timeline">,
  clock: (at: string) => string,
): string {
  const packets = data.statistics.logical_packets;
  const usual =
    data.range.since === data.default_range.since &&
    data.range.until === data.default_range.until;
  const total = `${packets.toLocaleString("en-US")} ${packets === 1 ? "packet" : "packets"} in ${usual ? `the last ${span(data.range)}` : "this time"}.`;
  const [first, second] = data.timeline.toSorted(
    (a, b) => b.logical_packets - a.logical_packets,
  );
  return first && second && first.logical_packets > second.logical_packets
    ? `${total} The busiest ${barLength(first).replace(/^1 (\w+)$/, "$1")} began at ${clock(first.since)}.`
    : total;
}

/** What a bar stands for, as the chart has no other scale. */
export function barSentence(timeline: Workspace["timeline"]): string {
  const [first] = timeline;
  if (!first) return "";
  const most = Math.max(...timeline.map((item) => item.logical_packets));
  const about = secondsBetween(first.since, first.until) % 1 ? "about " : "";
  return `Each bar is ${about}${barLength(first)}, and the highest is ${pluralize(most, "packet")}.`;
}
