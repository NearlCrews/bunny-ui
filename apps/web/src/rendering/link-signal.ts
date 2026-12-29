/** The same SNR bands for map lines, traceroute hops, and their text descriptions. */
export type LineStrength = "strong" | "good" | "faint" | "unknown";

export function lineStrength(snr: number | null | undefined): LineStrength {
  if (snr == null || !Number.isFinite(snr)) return "unknown";
  return snr >= 0 ? "strong" : snr < -15 ? "faint" : "good";
}

/** Stroke widths in screen pixels before the zoom adjustment for a traced route. */
export const RADIO_LINE_WIDTHS: Record<LineStrength, number> = {
  faint: 2.5,
  unknown: 3,
  good: 3.75,
  strong: 5,
};

/** Extra screen pixels for the contrast casing, split across both sides. */
export const LINK_CASING_WIDTH = 4;

/** Adjust a radio stroke from the same baseline at every signal strength. */
export const routeWidthDelta = (width: number): number =>
  width - RADIO_LINE_WIDTHS.good;
