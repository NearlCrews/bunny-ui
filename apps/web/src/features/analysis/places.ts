import type { Town } from "../../shared/weather-api";

interface Coordinates {
  latitude: number;
  longitude: number;
}

/** Round here already, so that the exact place never leaves the browser. */
export function coordinate(text: string, limit: number): number | null {
  const value = text.trim();
  if (!/^[+-]?\d{1,3}(\.\d+)?$/.test(value)) return null;
  const number = Number(value);
  return Math.abs(number) <= limit ? tenths(number) + 0 : null;
}

/** Round as the service does. A value in the middle goes to the even digit. */
const tenths = (value: number): number =>
  Math.abs(value) % 0.5 === 0.25
    ? Math.round(value * 5) / 5
    : Number(value.toFixed(1));

export const rounded = (place: Coordinates): Coordinates => ({
  latitude: tenths(place.latitude) + 0,
  longitude: tenths(place.longitude) + 0,
});

export const placeText = (place: Coordinates): string =>
  `${place.latitude.toFixed(1)}, ${place.longitude.toFixed(1)}`;

/** One of the person's own radios, with its rounded place. */
export interface RadioPlace {
  id: string;
  name: string;
  place: Coordinates;
}

const LISTENING = new Set(["connected", "simulated"]);

/** The own radios whose place is known. A connected one comes first. */
export function radioPlaces(mesh: {
  nodes: ReadonlyArray<{
    id: string;
    name: string;
    own_source_id?: string | null;
    position: Coordinates | null;
  }>;
  sources: ReadonlyArray<{ id: string; state: string }>;
}): RadioPlace[] {
  const listening = new Set(
    mesh.sources
      .filter((source) => LISTENING.has(source.state))
      .map((source) => source.id),
  );
  return mesh.nodes
    .flatMap(({ id, name, own_source_id, position }) =>
      own_source_id && position
        ? [
            {
              radio: { id, name, place: rounded(position) },
              waits: listening.has(own_source_id) ? 0 : 1,
            },
          ]
        : [],
    )
    .sort(
      (one, two) =>
        one.waits - two.waits || one.radio.name.localeCompare(two.radio.name),
    )
    .map((item) => item.radio);
}

/** Two choices with the same words get their places, so that a person can tell them apart. */
export function distinctLabels(
  items: ReadonlyArray<{ label: string; place: Coordinates }>,
): string[] {
  return items.map(({ label, place }) =>
    items.filter((item) => item.label === label).length > 1
      ? `${label} (${placeText(place)})`
      : label,
  );
}

/** The town, its region, and its country, without a repeated word such as Singapore. */
export const townText = ({ name, region, country }: Town): string =>
  [...new Set([name, region, country])].filter(Boolean).join(", ");

const MAX_NAME = 60;
/** The service refuses hidden characters and long names. */
const cleaned = (text: string, limit = MAX_NAME): string =>
  [...text.replace(/\s+/g, " ").replace(/\p{C}/gu, "").trim()]
    .slice(0, limit)
    .join("")
    .trimEnd();

/** The first of these names that no other place has, or the first one with a number. */
export function freeName(
  names: readonly string[],
  taken: readonly string[],
): string {
  const usable = names.map((name) => cleaned(name)).filter(Boolean);
  const free = usable.find((name) => !taken.includes(name));
  if (free) return free;
  const [base = "My place"] = usable;
  let next = base;
  for (let number = 2; taken.includes(next); number += 1)
    next = `${cleaned(base, MAX_NAME - 4)} ${number}`;
  return next;
}
