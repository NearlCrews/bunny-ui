import type { Series } from "../../shared/analysis-api";

export interface Plot {
  /** Lines between known values. A missing value ends a line. */
  lines: string;
  bars: Array<{ x: number; width: number; height: number }>;
  /** The periods without a known value beside bars. A dry period has no bar either. */
  unknown: Array<{ x: number; width: number }>;
  low: number;
  high: number;
}

export interface Domain {
  since: number;
  until: number;
}

/** Drawing units. The page stretches them to the width that it has. */
export const WIDTH = 1000;
export const HEIGHT = 100;

const time = (value: string): number => new Date(value).valueOf();
const FROM_ZERO = new Set<Series["metric"]>([
  "precipitation",
  "solar_radiation",
  "packets_in_hour",
  "typical_packets",
]);
/** The smallest and the largest known value. The axis can be wider. */
export function knownRange(series: Series): [number, number] | null {
  const values = series.points.flatMap((point) => point.value ?? []);
  return values.length ? [Math.min(...values), Math.max(...values)] : null;
}

const isAmount = (series: Series): boolean => series.metric === "precipitation";

/** One time axis for all rows, so that values above each other happened together. */
export function domainOf(series: readonly Series[]): Domain {
  const points = series.flatMap((item) => item.points);
  return {
    since: Math.min(...points.map((point) => time(point.since))),
    until: Math.max(...points.map((point) => time(point.until))),
  };
}

export function positionOf(at: string, domain: Domain): number {
  const share = (time(at) - domain.since) / (domain.until - domain.since || 1);
  return Math.min(Math.max(share, 0), 1);
}

export function plot(series: Series, domain: Domain): Plot {
  const known = knownRange(series);
  let [low, high] = known ?? [0, 1];
  if (series.unit === "%") [low, high] = [0, 100];
  else if (FROM_ZERO.has(series.metric)) low = 0;
  // Values that hardly differ must not look like a large change.
  const least = series.unit === "count" ? 1 : 2;
  if (high - low < least) {
    const middle = (high + low) / 2;
    high = low === 0 ? least : middle + least / 2;
    low = low === 0 ? 0 : middle - least / 2;
  }
  const y = (value: number): number =>
    HEIGHT - ((value - low) / (high - low)) * HEIGHT;
  const x = (at: string): number => positionOf(at, domain) * WIDTH;
  if (isAmount(series)) {
    const place = ({ since, until }: Series["points"][number]) => ({
      x: x(since),
      width: x(until) - x(since),
    });
    return {
      low,
      high,
      lines: "",
      bars: series.points.flatMap((point) =>
        point.value
          ? [{ ...place(point), height: HEIGHT - y(point.value) }]
          : [],
      ),
      unknown: known
        ? series.points.filter((point) => point.value === null).map(place)
        : [],
    };
  }
  let lines = "";
  let open = false;
  for (const point of series.points) {
    if (point.value === null) {
      open = false;
      continue;
    }
    const middle = (x(point.since) + x(point.until)) / 2;
    const place = `${middle.toFixed(1)} ${y(point.value).toFixed(1)}`;
    // A single value between two gaps still draws a dot.
    lines += open ? `L${place}` : `M${place}h0`;
    open = true;
  }
  return { low, high, lines, bars: [], unknown: [] };
}

export function valueAt(
  series: Series,
  moment: number,
): Series["points"][number] | null {
  return (
    series.points.find(
      (point) => time(point.since) <= moment && moment < time(point.until),
    ) ?? null
  );
}

/** Every start time of any row, for the table that shows the same values. */
export const startsOf = (series: readonly Series[]): string[] =>
  [
    ...new Set(
      series.flatMap((item) => item.points.map((point) => point.since)),
    ),
  ].sort();

/** The points of a typical day or week stand for its hours, and their dates mean nothing. */
export const isCycle = (series: Series): boolean =>
  series.metric === "typical_packets";

const WEEKDAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];
export function hourOfCycle(series: Series, at: number): string {
  const [first] = series.points;
  const place = first ? Math.floor((at - time(first.since)) / 3_600_000) : 0;
  const hour = `${String(place % 24).padStart(2, "0")}:00`;
  return series.points.length > 24
    ? `${WEEKDAYS[Math.floor(place / 24) % 7]} ${hour}`
    : hour;
}

/**
 * Put series with the same periods into one chart, because its table has one row for each
 * period. A typical day never shares the time axis of dated values.
 */
export function charts(series: readonly Series[]): Series[][] {
  const found = new Map<string, Series[]>();
  for (const item of series) {
    const [first] = item.points;
    const key = isCycle(item) ? item.id : `${first?.since} ${first?.until}`;
    found.set(key, [...(found.get(key) ?? []), item]);
  }
  return [...found.values()];
}

export interface Group {
  title: "Mesh" | "Weather";
  series: Series[];
}
/** Weather never mixes with what the mesh observed. */
export const grouped = (series: readonly Series[]): Group[] =>
  (
    [
      ["Mesh", (item: Series) => item.basis === "observed"],
      ["Weather", (item: Series) => item.basis !== "observed"],
    ] as const
  )
    .map(([title, matches]) => ({ title, series: series.filter(matches) }))
    .filter((group) => group.series.length > 0);
