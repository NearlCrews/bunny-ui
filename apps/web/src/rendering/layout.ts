import type { Point, SceneLink, SceneNode } from "./contracts";

export interface LayoutPoint {
  x: number;
  y: number;
  protocol: SceneNode["protocol"];
}
export interface LayoutRequest {
  revision: number;
  nodes: Pick<SceneNode, "id" | "protocol">[];
  links: Pick<SceneLink, "transmitter" | "receiver">[];
  /** The width of the free area for each unit of its height. */
  aspect?: number;
}
export type LayoutResponse =
  | { revision: number; positions: [string, LayoutPoint][] }
  | { revision: number; error: string };

type Bounded = () => void;

/** No two radios are closer than this. */
export const MIN_SPACING = 10;
const RING_STEP = 14;
/** From one side of the middle to the first radio. The two protocols never mix. */
const REGION_MARGIN = 14;
/** Between separate parts of the mesh. Names are wider than they are tall. */
const GAP_X = 32;
const GAP_Y = 20;
const MOST_COLUMNS = 40;
/** Two radios stand on a slope, so their names have different heights. */
const PAIR_ANGLE = -Math.PI / 6;
/** A mesh that grew this much gets a new drawing instead of additions at its edge. */
const GROWTH = 1.5;

const roundCoord = (value: number): number => Math.round(value * 100) / 100;

/**
 * Who hears whom. A radio is its place in the sorted IDs here, because numbers
 * keep the work for thousands of radios short.
 */
interface Mesh {
  neighbors: number[][];
  /** The last walk that came to each radio. */
  seen: Uint32Array;
  walks: number;
}

/** Radios by place, to find what is near without a look at each one. */
class Occupied {
  private readonly cells = new Map<number, Point[]>();
  private key(column: number, row: number): number {
    return column * 1e6 + row;
  }
  add(point: Point): void {
    const key = this.key(
      Math.floor(point.x / MIN_SPACING),
      Math.floor(point.y / MIN_SPACING),
    );
    const cell = this.cells.get(key);
    if (cell) cell.push(point);
    else this.cells.set(key, [point]);
  }
  isFree({ x, y }: Point): boolean {
    const column = Math.floor(x / MIN_SPACING);
    const row = Math.floor(y / MIN_SPACING);
    for (let left = column - 1; left <= column + 1; left += 1)
      for (let top = row - 1; top <= row + 1; top += 1)
        for (const point of this.cells.get(this.key(left, top)) ?? [])
          if (Math.hypot(point.x - x, point.y - y) < MIN_SPACING) return false;
    return true;
  }
}

/** The nearest free place around a radio that already has one. */
function placeBeside(
  anchor: Point,
  direction: -1 | 1,
  occupied: Occupied,
  bounded: Bounded,
): Point {
  let checks = 0;
  for (let ring = 1; ring < 2_000; ring += 1) {
    const radius = RING_STEP + (ring - 1) * MIN_SPACING;
    const steps = Math.min(96, 12 * ring);
    for (let step = 0; step < steps; step += 1) {
      checks += 1;
      if (checks % 256 === 0) bounded();
      const angle = (step * Math.PI * 2) / steps;
      const x = roundCoord(anchor.x + Math.cos(angle) * radius);
      if (x * direction < REGION_MARGIN) continue;
      const point = { x, y: roundCoord(anchor.y + Math.sin(angle) * radius) };
      if (occupied.isFree(point)) return point;
    }
  }
  throw new Error("Topology layout exceeded its placement budget.");
}

/** The radios in the order of their distance from the first ones, in links. */
function walk(starts: readonly number[], mesh: Mesh, bounded: Bounded) {
  mesh.walks += 1;
  const { neighbors, seen, walks } = mesh;
  const order = [...starts];
  const depth = starts.map(() => 0);
  /** The place in this order of the radio before. */
  const parent = starts.map(() => 0);
  for (const start of starts) seen[start] = walks;
  for (let place = 0; place < order.length; place += 1) {
    const next = (depth[place] ?? 0) + 1;
    for (const neighbor of neighbors[order[place] ?? 0] ?? []) {
      if (seen[neighbor] === walks) continue;
      seen[neighbor] = walks;
      depth.push(next);
      parent.push(place);
      order.push(neighbor);
    }
    if (place % 256 === 0) bounded();
  }
  return { order, depth, parent };
}

/** The radio with the most links, or the middle of a chain. */
function findRoot(
  members: readonly number[],
  mesh: Mesh,
  bounded: Bounded,
): number {
  const degree = (id: number): number => mesh.neighbors[id]?.length ?? 0;
  const root = members.reduce((best, id) =>
    degree(id) > degree(best) || (degree(id) === degree(best) && id < best)
      ? id
      : best,
  );
  if (degree(root) !== 2) return root;
  const end = walk([root], mesh, bounded).order.at(-1) ?? root;
  const { order, depth, parent } = walk([end], mesh, bounded);
  let middle = order.length - 1;
  for (let steps = (depth[middle] ?? 0) >> 1; steps > 0; steps -= 1)
    middle = parent[middle] ?? 0;
  return order[middle] ?? root;
}

/** One part of the mesh, with a point for each radio in the order. */
interface Block {
  order: number[];
  points: Point[];
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Rings around one radio. Every radio gets the angle that it and the radios
 * behind it need, and the rings are as wide as the fullest of them needs.
 */
function radialLayout(
  members: readonly number[],
  mesh: Mesh,
  bounded: Bounded,
): Block {
  const root = findRoot(members, mesh, bounded);
  const { order, depth, parent } = walk([root], mesh, bounded);
  const children = order.map((): number[] => []);
  for (let place = 1; place < order.length; place += 1)
    children[parent[place] ?? 0]?.push(place);
  const needs = new Float64Array(order.length);
  let inner = 0;
  let even = false;
  const deepest = Math.max(1, depth.at(-1) ?? 1);
  /** The extra room lies inside the first ring, or evenly between all rings. */
  const radius = (level: number): number =>
    level * RING_STEP + inner * (even ? level / deepest : 1);
  const measure = (): number => {
    needs.fill(0);
    // A little more than the arc, because the straight way is shorter.
    const own = Float64Array.from(
      { length: deepest + 1 },
      (_, level) => (MIN_SPACING * 1.05) / radius(level),
    );
    for (let place = order.length - 1; place > 0; place -= 1) {
      const all = Math.max(own[depth[place] ?? 0] ?? 0, needs[place] ?? 0);
      needs[place] = all;
      const above = parent[place] ?? 0;
      needs[above] = (needs[above] ?? 0) + all;
    }
    bounded();
    return needs[0] ?? 0;
  };
  const linked =
    members.reduce((sum, id) => sum + (mesh.neighbors[id]?.length ?? 0), 0) / 2;
  // A ring of radios bends at its root. Straight, its lines would lie on it.
  const bent = children[0]?.length === 2 && linked >= members.length;
  const circle = Math.PI * (bent ? 4 / 3 : 2);
  const widen = (): number => {
    let low = 0;
    let high = order.length * MIN_SPACING * (even ? deepest : 1);
    for (let step = 0; step < 14; step += 1) {
      inner = (low + high) / 2;
      if (measure() > circle) low = inner;
      else high = inner;
    }
    return high;
  };
  if (measure() > circle) {
    const inside = widen();
    even = true;
    const spread = widen();
    // Even rings use the middle too, but a full first ring makes them too wide.
    even = spread <= inside * 1.15;
    inner = even ? spread : inside;
    measure();
  }

  const points: Point[] = [{ x: 0, y: 0 }];
  const wedges: [number, number][] = [
    order.length === 2
      ? [PAIR_ANGLE, PAIR_ANGLE]
      : bent
        ? [-circle / 2, circle / 2]
        : [0, circle],
  ];
  children.forEach((kids, place) => {
    if (!kids.length) return;
    const [from, to] = wedges[place] ?? [0, circle];
    const level = depth[place] ?? 0;
    const total = kids.reduce((sum, kid) => sum + (needs[kid] ?? 0), 0);
    // Wider than this, and lines would cross the ring that they start from.
    const widest =
      level === 0
        ? to - from
        : Math.max(total, 2 * Math.acos(radius(level) / radius(level + 1)));
    const width = Math.min(to - from, widest);
    let cursor = (from + to - width) / 2;
    for (const kid of kids) {
      const share = ((needs[kid] ?? 0) / total) * width;
      const angle = cursor + share / 2;
      wedges[kid] = [cursor, cursor + share];
      cursor += share;
      points[kid] = {
        x: Math.cos(angle) * radius(level + 1),
        y: Math.sin(angle) * radius(level + 1),
      };
    }
  });
  let [left, right, bottom, top] = [0, 0, 0, 0];
  for (const { x, y } of points) {
    left = Math.min(left, x);
    right = Math.max(right, x);
    bottom = Math.min(bottom, y);
    top = Math.max(top, y);
  }
  return {
    order,
    points,
    left,
    top,
    width: right - left,
    height: top - bottom,
  };
}

interface Packing {
  corners: Point[];
  width: number;
  height: number;
}

function packRows(blocks: readonly Block[], limit: number): Packing {
  let [x, y, row, widest] = [0, 0, 0, 0];
  /** The blocks that stand below each other at the end of the row. */
  let column = { x: 0, width: 0, below: 0 };
  const corners = blocks.map(({ width, height }) => {
    // A single radio has no size, so the first one of all does not start a column.
    if (row && width <= column.width && column.below + height <= row) {
      const corner = { x: column.x, y: y + column.below };
      column.below += height + GAP_Y;
      return corner;
    }
    if (x > 0 && x + width > limit) {
      x = 0;
      y += row + GAP_Y;
      row = 0;
    }
    const corner = { x, y };
    column = { x, width, below: height + GAP_Y };
    widest = Math.max(widest, x + width);
    x += width + GAP_X;
    row = Math.max(row, height);
    return corner;
  });
  return { corners, width: widest, height: y + row };
}

/** Rows of blocks, the largest first, that fill the free area best. */
function packBlocks(blocks: readonly Block[], aspect: number): Packing {
  const scale = ({ width, height }: Packing): number =>
    Math.min(aspect / (width + GAP_X), 1 / (height + GAP_Y));
  let limit = 0;
  let best = packRows(blocks, 0);
  // The first row decides, and it can hold one block, two blocks, and so on.
  for (const { width } of blocks.slice(0, MOST_COLUMNS)) {
    limit += width;
    const next = packRows(blocks, limit + 0.01);
    if (scale(next) > scale(best)) best = next;
    limit += GAP_X;
  }
  return best;
}

function findMesh(
  ids: readonly string[],
  { nodes, links }: LayoutRequest,
): Mesh {
  const placeOf = new Map(ids.map((id, place) => [id, place]));
  const protocols = new Map(nodes.map(({ id, protocol }) => [id, protocol]));
  const all = ids.map((): number[] => []);
  for (const { transmitter, receiver } of links) {
    const from = placeOf.get(transmitter);
    const to = placeOf.get(receiver);
    if (from === undefined || to === undefined || from === to) continue;
    if (protocols.get(transmitter) !== protocols.get(receiver)) continue;
    all[from]?.push(to);
    all[to]?.push(from);
  }
  const neighbors = all.map((list) =>
    list.length > 1
      ? list.sort((a, b) => a - b).filter((id, at) => id !== list[at - 1])
      : list,
  );
  const size = (id: number): number => neighbors[id]?.length ?? 0;
  for (const list of neighbors)
    if (list.length > 1) list.sort((a, b) => size(b) - size(a) || a - b);
  return { neighbors, seen: new Uint32Array(ids.length), walks: 0 };
}

export function componentLayout(
  request: LayoutRequest,
  previous: ReadonlyMap<string, LayoutPoint> = new Map(),
): Map<string, LayoutPoint> {
  const started = performance.now();
  const bounded = (): void => {
    if (performance.now() - started > 200)
      throw new Error("Topology layout exceeded its 200 ms work budget.");
  };
  if (request.nodes.length > 10_000 || request.links.length > 50_000)
    throw new Error("Topology layout input exceeds its rendering budget.");
  const ids = request.nodes.map(({ id }) => id).sort();
  const mesh = findMesh(ids, request);
  bounded();
  const protocols = new Map(
    request.nodes.map(({ id, protocol }) => [id, protocol]),
  );
  const aspect = (request.aspect || 1) / new Set(protocols.values()).size || 1;
  const result = new Map<string, LayoutPoint>();

  for (const [protocol, direction] of [
    ["meshtastic", -1],
    ["meshcore", 1],
  ] as const) {
    // Only a radio that joins others has to look for a free place.
    let occupied: Occupied | null = null;
    let lowest = Number.POSITIVE_INFINITY;
    const place = (radio: number, { x, y }: Point): void => {
      const point = { x: roundCoord(x), y: roundCoord(y), protocol };
      result.set(ids[radio] ?? "", point);
      occupied?.add(point);
      lowest = Math.min(lowest, point.y);
    };
    const pointOf = (radio: number): LayoutPoint | undefined =>
      result.get(ids[radio] ?? "");
    ids.forEach((id, radio) => {
      const point = previous.get(id);
      if (point?.protocol === protocol && protocols.get(id) === protocol)
        place(radio, point);
    });

    const blocks: Block[] = [];
    const visited = new Set<number>();
    ids.forEach((id, seed) => {
      if (visited.has(seed) || protocols.get(id) !== protocol) return;
      const members = walk([seed], mesh, bounded).order;
      for (const member of members) visited.add(member);
      const known = members.filter(pointOf);
      if (!known.length) {
        blocks.push(radialLayout(members, mesh, bounded));
        return;
      }
      if (known.length === members.length) return;
      if (!occupied) {
        occupied = new Occupied();
        for (const point of result.values())
          if (point.protocol === protocol) occupied.add(point);
      }
      // New radios join from the known ones outward, so each has a neighbor.
      for (const radio of walk(known, mesh, bounded).order) {
        if (pointOf(radio)) continue;
        const beside = mesh.neighbors[radio]?.find(pointOf);
        const anchor = beside === undefined ? undefined : pointOf(beside);
        if (anchor)
          place(radio, placeBeside(anchor, direction, occupied, bounded));
      }
    });

    blocks.sort((a, b) => b.order.length - a.order.length);
    const { corners, width, height } = packBlocks(blocks, aspect);
    const start = {
      x: direction < 0 ? -REGION_MARGIN - width : REGION_MARGIN,
      // Below what is there, or beside the middle of the other protocol.
      y: Number.isFinite(lowest) ? lowest - GAP_Y : height / 2,
    };
    blocks.forEach(({ order, points, left, top }, index) => {
      const corner = corners[index] ?? { x: 0, y: 0 };
      const x = start.x + corner.x - left;
      const y = start.y - corner.y - top;
      points.forEach((point, offset) => {
        place(order[offset] ?? 0, { x: x + point.x, y: y + point.y });
      });
    });
    bounded();
  }
  return result;
}

/** Keeps radios at their place, until the mesh is so much larger that a new drawing is clearer. */
export function createLayout(): (
  request: LayoutRequest,
) => Map<string, LayoutPoint> {
  let positions = new Map<string, LayoutPoint>();
  let drawn = 0;
  return (request) => {
    const size = request.nodes.length;
    const fresh = size > drawn * GROWTH || size * GROWTH < drawn;
    const draw = (): void => {
      positions = componentLayout(request);
      drawn = size;
    };
    if (fresh) draw();
    else
      try {
        positions = componentLayout(request, positions);
      } catch {
        // Finding free places around a large hub can take longer than a new drawing.
        draw();
      }
    return positions;
  };
}
