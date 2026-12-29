const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export const secondsBetween = (from: string, to: string): number =>
  Math.max(0, (Date.parse(to) - Date.parse(from)) / 1000);

function age(
  seconds: number,
): [count: number, unit: "minute" | "hour" | "day"] {
  if (seconds < HOUR) return [Math.floor(seconds / MINUTE), "minute"];
  if (seconds < 2 * DAY) return [Math.floor(seconds / HOUR), "hour"];
  return [Math.floor(seconds / DAY), "day"];
}

/** For a list, where the end of each row has little room. */
export function shortAgo(at: string, now: string): string {
  const [count, unit] = age(secondsBetween(at, now));
  if (!count) return "just now";
  const short = { minute: "min", hour: "h", day: count === 1 ? "day" : "days" };
  return `${count} ${short[unit]} ago`;
}

export function longAgo(at: string, now: string): string {
  const [count, unit] = age(secondsBetween(at, now));
  return count ? `${count} ${unit}${count === 1 ? "" : "s"} ago` : "Just now";
}

export function longSpan(seconds: number): string {
  const [count, unit] = age(seconds);
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}
