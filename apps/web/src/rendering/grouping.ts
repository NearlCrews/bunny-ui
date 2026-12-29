import { FEET_PER_METER, METERS_PER_MILE } from "../shared/units";

/** What people set is a size on the screen, so the distance follows the zoom. */
export const GROUP_MIN_PX = 28;
export const GROUP_MAX_PX = 240;
export const GROUP_DEFAULT_PX = 48;

const EARTH_CIRCUMFERENCE_M = 40_075_016.686;
/** One tile of the map at a whole zoom level. */
const TILE_PX = 512;

/** Groups belong to a whole zoom level, and grow until the next one. */
export const screenPixels = (pixels: number, zoom: number): number =>
  pixels * 2 ** (zoom - Math.floor(zoom));

export const groupMeters = (
  pixels: number,
  zoom: number,
  latitude: number,
): number =>
  (pixels * EARTH_CIRCUMFERENCE_M * Math.cos((latitude * Math.PI) / 180)) /
  (TILE_PX * 2 ** Math.floor(zoom));

/** About a tenth off at most. More figures would only flicker while the map moves. */
function rounded(value: number): number {
  const step = 10 ** Math.floor(Math.log10(value));
  const lead = value / step;
  const parts = lead < 2 ? 10 : lead < 5 ? 2 : 1;
  const figure = Math.round(lead * parts) / parts;
  return Number((figure * step).toPrecision(2));
}

const say = (value: number, one: string, many: string): string =>
  `about ${value.toLocaleString("en-US")} ${value === 1 ? one : many}`;

export function distanceInWords(meters: number, miles: boolean): string {
  if (miles) {
    const distance = rounded(meters / METERS_PER_MILE);
    if (distance < 0.2)
      return say(rounded(meters * FEET_PER_METER), "foot", "feet");
    if (distance === 0.5) return "about half a mile";
    return say(distance, "mile", "miles");
  }
  const kilometers = rounded(meters / 1000);
  if (kilometers < 1) return say(rounded(meters), "meter", "meters");
  return say(kilometers, "kilometer", "kilometers");
}

const storageKey = "bunnyui.grouping";

export function readGrouping(): number {
  try {
    const value = Number(localStorage.getItem(storageKey));
    if (value >= GROUP_MIN_PX && value <= GROUP_MAX_PX) return value;
  } catch {
    // Without storage, every visit starts with the default.
  }
  return GROUP_DEFAULT_PX;
}

export function storeGrouping(pixels: number): void {
  try {
    if (pixels === GROUP_DEFAULT_PX) localStorage.removeItem(storageKey);
    else localStorage.setItem(storageKey, String(pixels));
  } catch {
    // The map still uses the choice when the browser refuses storage.
  }
}
