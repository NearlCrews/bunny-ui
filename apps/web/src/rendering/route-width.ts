import { RADIO_LINE_WIDTHS } from "./link-signal";

/** Screen-pixel widths keep a route visible as more of the map comes into view. */
export const ROUTE_WIDTH_STOPS = [
  { zoom: 9.3, width: 7.2, mqttScale: 0.65 },
  { zoom: 10.15, width: 5.2, mqttScale: 0.75 },
  { zoom: 10.86, width: RADIO_LINE_WIDTHS.good, mqttScale: 1 },
] as const;

const [regional, ...closerStops] = ROUTE_WIDTH_STOPS;

export function routeWidth(zoom: number): number {
  if (zoom <= regional.zoom) return regional.width;
  let low: (typeof ROUTE_WIDTH_STOPS)[number] = regional;
  for (const high of closerStops) {
    if (zoom <= high.zoom) {
      const fraction = (zoom - low.zoom) / (high.zoom - low.zoom);
      return low.width + fraction * (high.width - low.width);
    }
    low = high;
  }
  return low.width;
}
