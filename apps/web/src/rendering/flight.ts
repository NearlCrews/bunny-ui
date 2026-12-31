import type { Place, Point } from "./contracts";

/** One hop. An unknown one has radios between its ends that nobody named. */
export interface Leg {
  from: string;
  to: string;
  known: boolean;
  /** It went over MQTT, so no radio heard it. */
  mqtt?: true;
  /** The transport of a span across unnamed traceroute hops is unresolved. */
  transportUnknown?: true;
  /** Signal reported for this named radio hop, when available. */
  snr_db?: number;
  /** The first hop of one direction of a route. */
  first?: true;
  /** Named radios between the ends that have no place on the map. */
  via?: string[];
}

/** What one packet does: a ring where it starts, and then one step after another. */
export interface Flight {
  id: string;
  /** The radio that sent it. Unset when the sender is unknown or already shown. */
  origin: string | null;
  /** The hops of one step travel at the same time. */
  steps: Leg[][];
  /** A traceroute request or its reported path. */
  traced?: true;
  /** The radio that BunnyUI asked. A line points to it until the answer is here. */
  asks?: string;
  /** The flight whose question this one answers. */
  answers?: string;
}

export type Places = ReadonlyMap<string, Place>;

export interface TimedLeg extends Leg {
  start: number;
  duration: number;
}
export interface Ring {
  at: string;
  start: number;
  size: number;
}
/** When each part of a flight moves, in milliseconds from its start. */
export interface Timeline {
  legs: TimedLeg[];
  rings: Ring[];
  end: number;
}

const KNOWN_MS = 850;
const UNKNOWN_MS = 1_500;
const LEAD_MS = 350;
export const RING_MS = 900;
export const FADE_MS = 350;
/** Long enough to read the note, also when nothing can be drawn. */
const LEAST_MS = 1_500;
/** How long a whole path stays when the device asks for less motion. */
export const STILL_MS = 1_600;
/** Two starts in a second stay below the limit for flashes. */
const RINGS_PER_SECOND = 2;

export const samePlace = (a: Place, b: Place): boolean =>
  a.longitude === b.longitude && a.latitude === b.latitude;

/**
 * Join the hops of a traced route over the radios that have no place, so that the
 * route does not break off. The route did pass from one end of such a line to the
 * other, but the line is not a hop. A direction that starts or ends at a radio
 * without a place stays open there.
 */
export function bridge(legs: readonly Leg[], places: Places): Leg[] {
  const drawn: Leg[] = [];
  let open = null as Leg | null;
  for (const leg of legs) {
    const from: Leg | null = places.has(leg.from)
      ? leg
      : !leg.first && open?.to === leg.from
        ? {
            from: open.from,
            to: leg.to,
            known: false,
            transportUnknown: true,
            via: [...(open.via ?? []), leg.from],
          }
        : null;
    const arrived = places.has(leg.to);
    if (from && arrived) drawn.push(from);
    open = arrived ? null : from;
  }
  return drawn;
}

/**
 * Plan a flight over the places that are known. A reception by a radio without a
 * place is left out.
 */
export function schedule(flight: Flight, places: Places): Timeline {
  const legs: TimedLeg[] = [];
  const rings: Ring[] = [];
  let now = 0;
  if (flight.origin && places.has(flight.origin)) {
    for (const turn of flight.asks ? [0, 1, 2] : [0])
      rings.push({ at: flight.origin, start: turn * RING_MS, size: 1.5 });
    now = LEAD_MS;
  }
  const steps = flight.traced
    ? bridge(flight.steps.flat(), places).map((leg) => [leg])
    : flight.steps;
  for (const step of steps) {
    let longest = 0;
    for (const leg of step) {
      const from = places.get(leg.from);
      const to = places.get(leg.to);
      if (!from || !to) continue;
      // Both radios can be in one group, which has no inside to travel through.
      const duration = samePlace(from, to)
        ? 0
        : leg.known
          ? KNOWN_MS
          : UNKNOWN_MS;
      if (duration) legs.push({ ...leg, start: now, duration });
      rings.push({ at: leg.to, start: now + duration, size: 0.6 });
      longest = Math.max(longest, duration);
    }
    now += longest;
  }
  return {
    legs,
    rings,
    end: Math.max(
      LEAST_MS,
      ...legs.map((leg) => leg.start + leg.duration + FADE_MS),
      ...rings.map((ring) => ring.start + RING_MS),
    ),
  };
}

/** Leaves out rings that would start too often at one place. */
export class RingLimit {
  private readonly starts = new Map<string, number[]>();

  allow(place: Place, at: number): boolean {
    const key = `${place.longitude} ${place.latitude}`;
    const near = (this.starts.get(key) ?? []).filter(
      (start) => start > at - 10_000,
    );
    const allowed =
      near.filter((start) => Math.abs(start - at) < 1_000).length <
      RINGS_PER_SECOND;
    if (allowed) near.push(at);
    this.starts.set(key, near);
    return allowed;
  }

  clear(): void {
    this.starts.clear();
  }
}

/** Slow at both ends, so the eye finds where a hop starts and where it ends. */
export const ease = (part: number): number => part * part * (3 - 2 * part);

/** The space that a marker needs, so that a path ends at its edge. */
const MARKER_PX = 12;

/** A bent line. The way back bends to the other side, so both stay visible. */
export function bend(from: Point, to: Point): (part: number) => Point {
  const length = Math.hypot(to.x - from.x, to.y - from.y);
  const edge = Math.min(0.3, MARKER_PX / (length || 1));
  const middle = {
    x: (from.x + to.x) / 2 + (to.y - from.y) * 0.16,
    y: (from.y + to.y) / 2 - (to.x - from.x) * 0.16,
  };
  return (part) => {
    const along = edge + part * (1 - 2 * edge);
    const rest = 1 - along;
    const at = (a: number, b: number, c: number): number =>
      rest * rest * a + 2 * along * rest * b + along * along * c;
    return { x: at(from.x, middle.x, to.x), y: at(from.y, middle.y, to.y) };
  };
}
