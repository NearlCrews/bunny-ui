/**
 * What a person reads. Stored values, requests, and contracts stay in metric units, and this
 * module converts them once, at the display.
 *
 * The two parts are separate, because some regions have miles and degrees Celsius.
 */
export interface Units {
  /** Miles, feet, and miles per hour. */
  readonly miles: boolean;
  /** Degrees Fahrenheit, inches of rain, and inches of mercury. */
  readonly fahrenheit: boolean;
}

export type UnitSystem = "imperial" | "metric";
export type UnitChoice = "device" | UnitSystem;

export const METRIC: Units = { miles: false, fahrenheit: false };
export const IMPERIAL: Units = { miles: true, fahrenheit: true };

export const METERS_PER_MILE = 1609.344;
export const FEET_PER_METER = 3.280_84;
const PASCALS_PER_INCH = 3386.389;

const MILE_REGIONS = new Set(["US", "GB", "LR", "MM"]);
const FAHRENHEIT_REGIONS = new Set(["US", "LR"]);

/** The units that the region of a language uses. */
function regionUnits(language: string): Units {
  try {
    const region = new Intl.Locale(language).maximize().region ?? "";
    return {
      miles: MILE_REGIONS.has(region),
      fahrenheit: FAHRENHEIT_REGIONS.has(region),
    };
  } catch {
    return METRIC;
  }
}

export function unitsOf(choice: UnitChoice, language: string): Units {
  if (choice === "device") return regionUnits(language);
  return choice === "imperial" ? IMPERIAL : METRIC;
}

export interface Measure {
  symbol: string;
  /** The most digits after the point that still say something. */
  digits: number;
  /** Whether zero is only a point on the scale, as it is for a temperature. */
  shifted: boolean;
  /** Several stored values can be one sum. */
  toShown: (stored: number, count?: number) => number;
  toStored: (shown: number) => number;
}

const measure = (
  symbol: string,
  digits: number,
  factor = 1,
  offset = 0,
): Measure => ({
  symbol,
  digits,
  shifted: offset !== 0,
  toShown: (stored, count = 1) => stored * factor + offset * count,
  toStored: (shown) => (shown - offset) / factor,
});

/** For each stored unit: the part of the choice that decides, the metric unit, and the other. */
const MEASURES: Record<string, [keyof Units, Measure, Measure]> = {
  K: [
    "fahrenheit",
    measure("°C", 1, 1, -273.15),
    measure("°F", 1, 1.8, -459.67),
  ],
  degC: ["fahrenheit", measure("°C", 2), measure("°F", 1, 1.8, 32)],
  Pa: [
    "fahrenheit",
    measure("hPa", 1, 0.01),
    measure("inHg", 2, 1 / PASCALS_PER_INCH),
  ],
  hPa: [
    "fahrenheit",
    measure("hPa", 2),
    measure("inHg", 2, 100 / PASCALS_PER_INCH),
  ],
  mm: ["fahrenheit", measure("mm", 2), measure("in", 2, 1 / 25.4)],
  "m/s": [
    "miles",
    measure("m/s", 2),
    measure("mph", 1, 3600 / METERS_PER_MILE),
  ],
  m: ["miles", measure("m", 2), measure("ft", 1, FEET_PER_METER)],
  km: ["miles", measure("km", 2), measure("mi", 2, 1000 / METERS_PER_MILE)],
};

/** How to show a stored unit. A unit without a second system, such as dB, has no entry. */
export function measureOf(unit: string, units: Units): Measure | undefined {
  const found = Object.hasOwn(MEASURES, unit) ? MEASURES[unit] : undefined;
  return found && (units[found[0]] ? found[2] : found[1]);
}

/** Digits for a shown value. A small amount never looks like zero. */
export const shownDigits = (
  value: number,
  { digits, shifted }: Pick<Measure, "digits" | "shifted">,
): Intl.NumberFormatOptions =>
  !shifted && value !== 0 && Math.abs(value) < 0.5 * 10 ** -digits
    ? { maximumSignificantDigits: 1 }
    : { maximumFractionDigits: digits };

/** A stored value in its shown unit, without the name of the unit. */
export function shownNumber(stored: number, unit: Measure, count = 1): string {
  const value = unit.toShown(stored, count);
  return value.toLocaleString("en-US", {
    ...shownDigits(value, unit),
    // A temperature just below zero is not "-0".
    signDisplay: "negative",
  });
}

/** A stored value with its unit, or null for a unit that has only one system. */
export function measured(
  stored: number,
  unit: string,
  units: Units,
): string | null {
  const shown = measureOf(unit, units);
  return shown ? `${shownNumber(stored, shown)} ${shown.symbol}` : null;
}

/** A distance that is only roughly known. */
export function roughDistance(meters: number, { miles }: Units): string {
  if (miles) {
    const distance = meters / METERS_PER_MILE;
    if (distance >= 0.2) return `${distance.toFixed(1)} mi`;
    const feet = Math.max(1, Math.round(meters * FEET_PER_METER));
    return `${Number(feet.toPrecision(2)).toLocaleString("en-US")} ft`;
  }
  const whole = Math.max(1, Math.round(meters));
  return whole < 1000 ? `${whole} m` : `${(meters / 1000).toFixed(1)} km`;
}

/** A fixed distance of a sentence, which already says "about". */
export const wholeDistance = (kilometers: number, { miles }: Units): string =>
  miles
    ? `${Math.round((kilometers * 1000) / METERS_PER_MILE)} miles`
    : `${kilometers} km`;
