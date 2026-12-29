import type { Point, Scene, SceneNode } from "./contracts";
import { type LayoutPoint, MIN_SPACING } from "./layout";
import type { ScreenBox } from "./map-data";
import { type PreparedScene, resolveFreshness, SMALL_MESH } from "./scene";

export const NAME_SIZE = 13;
export const NAME_PADDING = 4;
/** The library starts a name this far from the edge of its marker. */
const NAME_MARGIN = 5;
/** The tallest and the lowest line of text that a name can have. */
const TEXT_TALL = 18;
const TEXT_LOW = 8;
/** Room between two names, and around the marker of another radio. */
const CLEARANCE = 2;
const NAME_LENGTH = 32;
const NAME_LIMIT = 200;
const CELL = 64;

/** Room at the edge of the first view, for the names of the outer radios. */
const EDGE_X = 110;
const EDGE_X_PART = 0.14;
const EDGE_Y = 40;
/** Two radios alone stand near each other, not at two edges. */
const MAX_SCALE = 16;
/** Further out, the markers would lie on each other. */
export const FARTHEST_VIEW = 1.4;

export interface Frame {
  center: Point;
  /** Pixels for one unit of the layout while the camera shows everything. */
  scale: number;
  width: number;
  height: number;
}
export interface CameraView extends Point {
  ratio: number;
}

export type NameSide = "above" | "below" | "right" | "left";
export interface GraphMarker {
  id: string;
  /** The place in the layout. Up is positive. */
  x: number;
  y: number;
  size: number;
  /** The width of the text in pixels. */
  textWidth: number;
  /** Points away from the lines of this radio. Up is positive. */
  away: Point;
}

/** Fits every radio into the area, with room for names. */
export function frameGraph(
  points: Iterable<Point>,
  width: number,
  height: number,
): Frame {
  let left = Number.POSITIVE_INFINITY;
  let right = Number.NEGATIVE_INFINITY;
  let bottom = Number.POSITIVE_INFINITY;
  let top = Number.NEGATIVE_INFINITY;
  for (const { x, y } of points) {
    left = Math.min(left, x);
    right = Math.max(right, x);
    bottom = Math.min(bottom, y);
    top = Math.max(top, y);
  }
  if (left > right) left = right = bottom = top = 0;
  const wide = width - 2 * Math.min(EDGE_X, width * EDGE_X_PART);
  const tall = height - 2 * Math.min(EDGE_Y, height / 4);
  return {
    center: { x: (left + right) / 2, y: (bottom + top) / 2 },
    scale: Math.min(
      MAX_SCALE,
      wide / Math.max(1, right - left),
      tall / Math.max(1, top - bottom),
    ),
    width,
    height,
  };
}

/** The part of the layout that fills the area, for the library. */
export function frameBox({ center, scale, width, height }: Frame): {
  x: [number, number];
  y: [number, number];
} {
  const x = width / scale / 2;
  const y = height / scale / 2;
  return {
    x: [center.x - x, center.x + x],
    y: [center.y - y, center.y + y],
  };
}

/** Where the library draws a place of the layout. */
export function projectGraph(
  { center, scale, width, height }: Frame,
  camera: CameraView,
): (point: Point) => Point {
  const pixels = scale / camera.ratio;
  // The camera measures in parts of the longer side.
  const side = Math.max(width, height) / scale;
  const x = center.x + (camera.x - 0.5) * side;
  const y = center.y + (camera.y - 0.5) * side;
  return (point) => ({
    x: width / 2 + (point.x - x) * pixels,
    y: height / 2 - (point.y - y) * pixels,
  });
}

/** Markers grow more slowly than the distances between them. */
export const markerScale = (ratio: number): number => Math.sqrt(ratio);

const between = (low: number, value: number, high: number): number =>
  Math.max(low, Math.min(high, value));

function nameOf(node: SceneNode, selected: boolean): string {
  const name = node.name.trim() || node.id;
  // The mark is the same as on the map, and does not depend on a color.
  const short = `${node.look ? "! " : ""}${
    name.length > NAME_LENGTH ? `${name.slice(0, NAME_LENGTH - 1)}…` : name
  }`;
  if (!selected) return short;
  const freshness = resolveFreshness(node.freshness);
  return freshness === "stale"
    ? `${short} (not heard lately)`
    : freshness === "unknown"
      ? `${short} (time unknown)`
      : short;
}

/** The radios with their size and name, in the order in which names get room. */
export function markersOf(
  scene: Scene,
  { nodes, links, layoutLinks }: PreparedScene,
  positions: ReadonlyMap<string, LayoutPoint>,
  { scale }: Pick<Frame, "scale">,
  measure: (text: string) => number,
): (GraphMarker & { node: SceneNode; label: string })[] {
  const neighbors = new Set<string>();
  if (scene.selected)
    for (const link of links) {
      if (link.transmitter === scene.selected) neighbors.add(link.receiver);
      if (link.receiver === scene.selected) neighbors.add(link.transmitter);
    }
  const away = new Map<string, { x: number; y: number; links: number }>();
  const push = (id: string, x: number, y: number): void => {
    const sum = away.get(id) ?? { x: 0, y: 0, links: 0 };
    away.set(id, { x: sum.x - x, y: sum.y - y, links: sum.links + 1 });
  };
  for (const { transmitter, receiver } of layoutLinks) {
    const from = positions.get(transmitter);
    const to = positions.get(receiver);
    if (!from || !to) continue;
    const length = Math.hypot(to.x - from.x, to.y - from.y) || 1;
    const [x, y] = [(to.x - from.x) / length, (to.y - from.y) / length];
    push(transmitter, x, y);
    push(receiver, -x, -y);
  }
  const spacing = scale * MIN_SPACING;
  const small = nodes.length <= SMALL_MESH;
  const rank = (node: SceneNode): number =>
    node.id === scene.selected
      ? 0
      : node.own
        ? 1
        : node.look
          ? 2
          : node.watched
            ? 3
            : neighbors.has(node.id)
              ? 4
              : 5;
  return nodes
    .flatMap((node) => {
      const point = positions.get(node.id);
      if (!point) return [];
      const place = rank(node);
      const label = nameOf(node, place === 0);
      const { x = 0, y = 0, links: count = 0 } = away.get(node.id) ?? {};
      return {
        id: node.id,
        node,
        label,
        x: point.x,
        y: point.y,
        rank: place,
        count,
        // Markers become smaller before they touch.
        size:
          place === 0
            ? between(3, spacing * 0.6, 8)
            : place < 5 || small
              ? between(2, spacing * 0.42, 6)
              : between(1.5, spacing * 0.35, 4),
        textWidth: measure(label),
        away: { x: x / (count || 1), y: y / (count || 1) },
      };
    })
    .sort(
      (a, b) => a.rank - b.rank || b.count - a.count || (a.id < b.id ? -1 : 1),
    );
}

/** The area of a name, with its background. It is never smaller than the drawn one. */
export function nameBox(
  { x, y }: Point,
  size: number,
  textWidth: number,
  side: NameSide,
): ScreenBox {
  const start = size + NAME_MARGIN;
  const half = NAME_SIZE / 2 + NAME_PADDING;
  if (side === "right" || side === "left") {
    const near = start - NAME_PADDING;
    const far = start + textWidth + NAME_PADDING;
    const [left, right] = side === "right" ? [near, far] : [-far, -near];
    return {
      left: x + left,
      right: x + right,
      top: y - half - 1,
      bottom: y + half + 1,
    };
  }
  const near = start + TEXT_LOW / 2 - half;
  const far = start + TEXT_TALL / 2 + half;
  const [top, bottom] = side === "below" ? [near, far] : [-far, -near];
  return {
    left: x - textWidth / 2 - NAME_PADDING,
    right: x + textWidth / 2 + NAME_PADDING,
    top: y + top,
    bottom: y + bottom,
  };
}

export const boxesMeet = (a: ScreenBox, b: ScreenBox): boolean =>
  a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

const DIRECTIONS: [side: NameSide, x: number, y: number, bonus: number][] = [
  ["above", 0, 1, 0.3],
  ["below", 0, -1, 0.2],
  ["right", 1, 0, 0.1],
  ["left", -1, 0, 0],
];

/** The side without lines first. A name that has a side keeps it. */
function sidesFor({ away }: GraphMarker, kept?: NameSide): NameSide[] {
  return DIRECTIONS.map(([side, x, y, bonus]) => ({
    side,
    score: side === kept ? 9 : x * away.x + y * away.y + bonus,
  }))
    .sort((a, b) => b.score - a.score)
    .map(({ side }) => side);
}

/**
 * Chooses which radios show their name, and at which side. The first radios go
 * first. No name meets another name, the marker of another radio, or the edge.
 */
export function placeNames(
  markers: readonly GraphMarker[],
  frame: Frame,
  camera: CameraView,
  previous: ReadonlyMap<string, NameSide> = new Map(),
): Map<string, NameSide> {
  const project = projectGraph(frame, camera);
  const cells = new Map<string, { box: ScreenBox; owner: string }[]>();
  const cellsOf = (box: ScreenBox): string[] => {
    const keys: string[] = [];
    for (let x = Math.floor(box.left / CELL); x * CELL <= box.right; x += 1)
      for (let y = Math.floor(box.top / CELL); y * CELL <= box.bottom; y += 1)
        keys.push(`${x}:${y}`);
    return keys;
  };
  const occupy = (box: ScreenBox, owner: string): void => {
    for (const key of cellsOf(box)) {
      const cell = cells.get(key);
      if (cell) cell.push({ box, owner });
      else cells.set(key, [{ box, owner }]);
    }
  };
  const isFree = (box: ScreenBox, owner: string): boolean =>
    box.left >= 0 &&
    box.top >= 0 &&
    box.right <= frame.width &&
    box.bottom <= frame.height &&
    cellsOf(box).every((key) =>
      (cells.get(key) ?? []).every(
        (item) => item.owner === owner || !boxesMeet(box, item.box),
      ),
    );

  const inView: { marker: GraphMarker; point: Point; size: number }[] = [];
  for (const marker of markers) {
    const point = project(marker);
    const size = marker.size / markerScale(camera.ratio);
    const room = size + CLEARANCE;
    const { x, y } = point;
    if (
      x < -room ||
      y < -room ||
      x > frame.width + room ||
      y > frame.height + room
    )
      continue;
    inView.push({ marker, point, size });
    occupy(
      { left: x - room, right: x + room, top: y - room, bottom: y + room },
      marker.id,
    );
  }
  const names = new Map<string, NameSide>();
  for (const { marker, point, size } of inView) {
    if (names.size >= NAME_LIMIT) break;
    for (const side of sidesFor(marker, previous.get(marker.id))) {
      const box = nameBox(point, size, marker.textWidth, side);
      if (!isFree(box, marker.id)) continue;
      names.set(marker.id, side);
      occupy(
        {
          left: box.left - CLEARANCE,
          right: box.right + CLEARANCE,
          top: box.top - CLEARANCE,
          bottom: box.bottom + CLEARANCE,
        },
        `name of ${marker.id}`,
      );
      break;
    }
  }
  return names;
}
