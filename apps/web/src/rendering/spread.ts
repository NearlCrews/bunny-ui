import type { SceneNode } from "./contracts";

const METERS_PER_DEGREE = 111_195;
/** Far enough apart to press at the closest zoom. */
const EXACT_GAP_M = 20;
/** Parts of the distance within which a rounded place is right. */
const ROUNDED_GAP = 0.6;
const ROUNDED_LIMIT = 0.8;
/** The map ends here. */
const MAX_LATITUDE = 85;

type Placed = SceneNode & { position: NonNullable<SceneNode["position"]> };

/** About one meter. Two radios on one desk report no closer than that. */
const placeKey = ({ position }: Placed): string =>
  `${position.latitude.toFixed(5)} ${position.longitude.toFixed(5)}`;

/**
 * Radios report rounded places, so several of them share one point, and no zoom
 * would take them apart. They are drawn in a ring around it, inside the area
 * where each of them can be. An own radio stays in the middle.
 */
export function spreadNodes(nodes: readonly SceneNode[]): SceneNode[] {
  const places = new Map<string, Placed[]>();
  for (const node of nodes) {
    if (!node.position) continue;
    const placed = node as Placed;
    const key = placeKey(placed);
    const known = places.get(key);
    if (known) known.push(placed);
    else places.set(key, [placed]);
  }
  const moved = new Map<string, SceneNode>();
  for (const shared of places.values()) {
    if (shared.length < 2) continue;
    const own = shared.filter((node) => node.own);
    const ring = own.length === 1 ? shared.filter((node) => !node.own) : shared;
    // The order does not depend on what was heard last, so nothing jumps.
    ring.sort((a, b) => (a.id < b.id ? -1 : 1));
    const radius = ringRadius(ring, own.length === 1);
    ring.forEach((node, index) => {
      const angle = (index / ring.length) * 2 * Math.PI;
      moved.set(node.id, {
        ...node,
        position: shift(node.position, radius, angle),
      });
    });
  }
  return nodes.map((node) => moved.get(node.id) ?? node);
}

/** How far from the reported place a radio can be. Zero when it did not say. */
function reach({ position }: Placed): number {
  if (position.precision_m) return position.precision_m;
  const bounds = position.precision_bounds;
  if (!bounds) return 0;
  const height = bounds.north - bounds.south;
  const width =
    ((bounds.east - bounds.west + 360) % 360) *
    Math.cos((position.latitude * Math.PI) / 180);
  const meters = (Math.min(height, width) / 2) * METERS_PER_DEGREE;
  return Math.max(meters, 0);
}

function ringRadius(ring: readonly Placed[], occupied: boolean): number {
  const precision = Math.min(...ring.map(reach));
  const rounded = precision > 2 * EXACT_GAP_M;
  const gap = rounded ? precision * ROUNDED_GAP : EXACT_GAP_M;
  const radius =
    ring.length < 2 ? gap : gap / (2 * Math.sin(Math.PI / ring.length));
  const wide = occupied ? Math.max(gap, radius) : radius;
  return rounded ? Math.min(wide, precision * ROUNDED_LIMIT) : wide;
}

function shift(
  position: Placed["position"],
  meters: number,
  angle: number,
): Placed["position"] {
  const latitude = Math.max(
    -MAX_LATITUDE,
    Math.min(
      MAX_LATITUDE,
      position.latitude + (meters * Math.cos(angle)) / METERS_PER_DEGREE,
    ),
  );
  const east =
    (meters * Math.sin(angle)) /
    (METERS_PER_DEGREE * Math.cos((latitude * Math.PI) / 180));
  const longitude = ((position.longitude + east + 540) % 360) - 180;
  return { ...position, latitude, longitude };
}
