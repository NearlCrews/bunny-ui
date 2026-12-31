import type { LineOwner } from "./contracts";

/** The color role of each owner's lines, on the map and in the graph. */
export const OWNER_COLORS = {
  own: "line",
  opened: "lineOpened",
  other: "lineOther",
} as const satisfies Record<LineOwner, string>;

/** The two ends of a line decide whose it is. The radio that reported it does not. */
export const lineOwner = (
  ends: readonly (string | null)[],
  isOwn: (id: string) => boolean,
  opened: string | null | undefined,
): LineOwner =>
  ends.some((id) => id !== null && isOwn(id))
    ? "own"
    : ends.some((id) => id !== null && id === opened)
      ? "opened"
      : "other";

/** The width of each owner's lines in the graph, where a dash has another meaning. */
export const GRAPH_WIDTHS = {
  own: 2.5,
  opened: 2,
  other: 1.5,
} as const satisfies Record<LineOwner, number>;

/** What an eye sees of a dashed line, in screen pixels: painted, then clear. */
const DASHES = { opened: [20, 7], other: [10, 6] } as const;

/**
 * The dashes of a radio line, in pixels, for a stroke with round ends. Such ends
 * add one width to each dash and take it from the gap, so a wide line needs a
 * shorter dash to look the same. Empty for a solid line.
 */
export function radioDash(owner: LineOwner, width: number): number[] {
  if (owner === "own") return [];
  const [painted, clear] = DASHES[owner];
  return [Math.max(0, painted - width), clear + width];
}

/** The round dots of a line over MQTT, in pixels, whoever owns the line. */
export const mqttDash = (width: number): number[] => [0, 2 * width];
