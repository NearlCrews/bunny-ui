import type {
  FeatureCollection,
  LineString,
  MultiLineString,
  Point,
  Polygon,
} from "geojson";
import type { StyleSpecification } from "maplibre-gl";
import type { RendererColors } from "./colors";
import type { Place, Scene, SceneNode } from "./contracts";
import { coordinateGrid } from "./grid";
import { lineStrength } from "./link-signal";
import {
  evidenceKind,
  hasPosition,
  isMqttHop,
  isPinned,
  type MarkerState,
  markerState,
  openLine,
  type PreparedScene,
} from "./scene";

export const mapLabelLimit = 24;
export const mapLabelMaxLength = 32;

export interface MapLabelCandidate {
  id: string;
  text: string;
  longitude: number;
  latitude: number;
  selected: boolean;
  /** The name stands above its marker, because there is no room below. */
  above?: boolean;
  state: MarkerState;
  priority: number;
  lastHeard: number;
}

export interface ProjectedPoint {
  x: number;
  y: number;
}

export interface ScreenBox {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

function normalizeLongitude(longitude: number): number {
  return ((((longitude + 180) % 360) + 360) % 360) - 180;
}

function mercatorY(latitude: number): number {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, latitude));
  const radians = (clamped * Math.PI) / 180;
  return Math.log(Math.tan(Math.PI / 4 + radians / 2));
}

function inverseMercatorY(y: number): number {
  return ((2 * Math.atan(Math.exp(y)) - Math.PI / 2) * 180) / Math.PI;
}

export function shortestArcBounds(
  points: ReadonlyArray<{ longitude: number; latitude: number }>,
): [[number, number], [number, number]] | null {
  if (!points.length) return null;
  let south = Number.POSITIVE_INFINITY;
  let north = Number.NEGATIVE_INFINITY;
  const longitudes: number[] = [];
  for (const point of points) {
    if (!Number.isFinite(point.longitude) || !Number.isFinite(point.latitude))
      continue;
    south = Math.min(south, point.latitude);
    north = Math.max(north, point.latitude);
    longitudes.push(normalizeLongitude(point.longitude));
  }
  if (!longitudes.length) return null;
  longitudes.sort((a, b) => a - b);
  const first = longitudes[0] ?? 0;
  const last = longitudes[longitudes.length - 1] ?? 0;
  let largestGap = first + 360 - last;
  let gapIndex = longitudes.length - 1;
  for (let index = 0; index < longitudes.length - 1; index += 1) {
    const current = longitudes[index] ?? 0;
    const next = longitudes[index + 1] ?? 0;
    const gap = next - current;
    if (gap > largestGap + 1e-9) {
      largestGap = gap;
      gapIndex = index;
    }
  }
  let west: number;
  let east: number;
  if (gapIndex === longitudes.length - 1) {
    west = first;
    east = last;
  } else {
    west = longitudes[gapIndex + 1] ?? 0;
    east = (longitudes[gapIndex] ?? 0) + 360;
    if ((west + east) / 2 > 180) {
      west -= 360;
      east -= 360;
    }
  }
  return [
    [west, south],
    [east, north],
  ];
}

/** So many radios give a first picture that says something. */
const FIRST_PICTURE = 8;

/**
 * The own radios and those that they hear directly. When these are few, the
 * nearest others belong to the first picture too.
 */
export function aroundOwn(nodes: readonly SceneNode[]): SceneNode[] {
  const near = nodes.filter((node) => node.own || node.direct);
  const middle = near.find((node) => node.own)?.position;
  if (!middle || near.length >= FIRST_PICTURE) return near;
  const width = Math.cos((middle.latitude * Math.PI) / 180);
  const distance = ({ position }: SceneNode): number => {
    if (!position) return Number.POSITIVE_INFINITY;
    const east = normalizeLongitude(position.longitude - middle.longitude);
    return Math.hypot(east * width, position.latitude - middle.latitude);
  };
  const others = nodes
    .filter((node) => !near.includes(node))
    .sort((a, b) => distance(a) - distance(b));
  return [...near, ...others.slice(0, FIRST_PICTURE - near.length)];
}

export function shortestArcGeometry(
  from: { longitude: number; latitude: number },
  to: { longitude: number; latitude: number },
): LineString | MultiLineString {
  let delta = to.longitude - from.longitude;
  if (delta > 180) delta -= 360;
  else if (delta < -180) delta += 360;
  const endLongitude = from.longitude + delta;
  if (endLongitude > 180) {
    const t = (180 - from.longitude) / delta;
    const crossingLat = inverseMercatorY(
      mercatorY(from.latitude) +
        t * (mercatorY(to.latitude) - mercatorY(from.latitude)),
    );
    const segments: number[][][] = [];
    if (from.longitude < 180)
      segments.push([
        [from.longitude, from.latitude],
        [180, crossingLat],
      ]);
    const wrappedEnd = endLongitude - 360;
    if (wrappedEnd > -180)
      segments.push([
        [-180, crossingLat],
        [wrappedEnd, to.latitude],
      ]);
    if (segments.length === 1 && segments[0])
      return { type: "LineString", coordinates: segments[0] };
    return { type: "MultiLineString", coordinates: segments };
  }
  if (endLongitude < -180) {
    const t = (-180 - from.longitude) / delta;
    const crossingLat = inverseMercatorY(
      mercatorY(from.latitude) +
        t * (mercatorY(to.latitude) - mercatorY(from.latitude)),
    );
    const segments: number[][][] = [];
    if (from.longitude > -180)
      segments.push([
        [from.longitude, from.latitude],
        [-180, crossingLat],
      ]);
    const wrappedEnd = endLongitude + 360;
    if (wrappedEnd < 180)
      segments.push([
        [180, crossingLat],
        [wrappedEnd, to.latitude],
      ]);
    if (segments.length === 1 && segments[0])
      return { type: "LineString", coordinates: segments[0] };
    return { type: "MultiLineString", coordinates: segments };
  }
  return {
    type: "LineString",
    coordinates: [
      [from.longitude, from.latitude],
      [endLongitude, to.latitude],
    ],
  };
}

export function formatMapLabel(node: Pick<SceneNode, "id" | "name">): string {
  const raw = node.name.trim() || node.id;
  if (raw.length <= mapLabelMaxLength) return raw;
  return `${raw.slice(0, mapLabelMaxLength - 1)}…`;
}

/** Which names to show first while there is no room for all of them. */
export function rankMapLabels(
  scene: Scene,
  prepared: PreparedScene,
  eligibleIds?: ReadonlySet<string>,
  limit = 128,
): MapLabelCandidate[] {
  const candidates: MapLabelCandidate[] = [];
  for (const node of prepared.nodes) {
    if (!node.position) continue;
    if (eligibleIds && !isPinned(scene, node) && !eligibleIds.has(node.id))
      continue;
    const selected = node.id === scene.selected;
    const state = markerState(node);
    candidates.push({
      id: node.id,
      text: formatMapLabel(node),
      longitude: node.position.longitude,
      latitude: node.position.latitude,
      selected,
      state,
      priority: selected
        ? 0
        : node.own
          ? 1
          : state === "look"
            ? 2
            : node.watched
              ? 3
              : 4,
      lastHeard: node.lastHeard ?? 0,
    });
  }
  candidates.sort(
    (a, b) =>
      a.priority - b.priority ||
      b.lastHeard - a.lastHeard ||
      (a.id < b.id ? -1 : a.id > b.id ? 1 : 0),
  );
  return candidates.slice(0, Math.max(1, limit));
}

function overlaps(a: ScreenBox, b: ScreenBox): boolean {
  return !(
    a.right < b.left ||
    a.left > b.right ||
    a.bottom < b.top ||
    a.top > b.bottom
  );
}

/** How far a round mark moves so that it covers none of these points. */
export function stepAside(
  mark: ProjectedPoint,
  room: number,
  points: readonly ProjectedPoint[],
): [right: number, down: number] {
  let { x, y } = mark;
  for (const point of points) {
    const away = Math.hypot(x - point.x, y - point.y);
    if (away >= room) continue;
    // Straight up when both are at one place.
    const scale = away ? room / away : 0;
    x = point.x + (x - point.x) * scale;
    y = scale ? point.y + (y - point.y) * scale : point.y - room;
  }
  return [Math.round(x - mark.x), Math.round(y - mark.y)];
}

/** Half the size of a marker that a name must not cover. */
const MARKER_HALF = 9;
const PINNED_PRIORITY = 3;
const NAME_HEIGHT = 24;

/** The space between the middle of a marker and the name below it. */
export const labelOffset = (selected: boolean): number => (selected ? 18 : 14);

/** How far the top of a name is below the middle of its marker. */
export const labelTop = ({
  selected,
  above,
}: Pick<MapLabelCandidate, "selected" | "above">): number =>
  above ? -labelOffset(selected) - NAME_HEIGHT : labelOffset(selected);

/** Names go below their markers, or above where there is no room below. */
export function placeMapLabels(
  candidates: ReadonlyArray<MapLabelCandidate>,
  project: (longitude: number, latitude: number) => ProjectedPoint,
  viewport: { width: number; height: number; padding?: Partial<ScreenBox> },
  obstacles: ReadonlyArray<ScreenBox> = [],
  limit = mapLabelLimit,
): MapLabelCandidate[] {
  const placed: MapLabelCandidate[] = [];
  const boxes: ScreenBox[] = [...obstacles];
  const { padding } = viewport;
  const pinned = candidates.flatMap(({ id, priority, longitude, latitude }) => {
    if (priority > PINNED_PRIORITY) return [];
    const { x, y } = project(longitude, latitude);
    return Number.isFinite(x) && Number.isFinite(y) ? [{ id, x, y }] : [];
  });
  const isFree = (box: ScreenBox, own: string): boolean =>
    box.left >= (padding?.left ?? 0) &&
    box.right <= viewport.width - (padding?.right ?? 0) &&
    box.top >= (padding?.top ?? 0) &&
    box.bottom <= viewport.height - (padding?.bottom ?? 0) &&
    !boxes.some((existing) => overlaps(box, existing)) &&
    !pinned.some(
      ({ id, x, y }) =>
        id !== own &&
        x + MARKER_HALF > box.left &&
        x - MARKER_HALF < box.right &&
        y + MARKER_HALF > box.top &&
        y - MARKER_HALF < box.bottom,
    );
  for (const candidate of candidates) {
    if (placed.length >= limit) break;
    const point = project(candidate.longitude, candidate.latitude);
    if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) continue;
    const width = Math.min(208, Math.max(48, candidate.text.length * 7.5 + 16));
    for (const above of [false, true]) {
      const name = above ? { ...candidate, above } : candidate;
      const top = point.y + labelTop(name);
      const box: ScreenBox = {
        left: point.x - width / 2 - 4,
        right: point.x + width / 2 + 4,
        top: top - 4,
        bottom: top + NAME_HEIGHT + 4,
      };
      // The selected radio always has its name.
      if (!candidate.selected && !isFree(box, candidate.id)) continue;
      placed.push(name);
      boxes.push(box);
      break;
    }
  }
  return placed;
}

export function offlineStyle(colors: RendererColors): StyleSpecification {
  const features = coordinateGrid({
    west: -180,
    east: 180,
    south: -85,
    north: 85,
  }).data;
  return {
    version: 8,
    transition: { duration: 0, delay: 0 },
    sources: { "coordinate-grid": { type: "geojson", data: features } },
    layers: [
      {
        id: "canvas",
        type: "background",
        paint: { "background-color": colors.land },
      },
      {
        id: "coordinate-grid",
        type: "line",
        source: "coordinate-grid",
        paint: {
          "line-color": colors.outline,
          "line-width": 1,
          "line-opacity": 0.48,
        },
      },
    ],
  };
}

export function pointData(
  scene: Scene,
  prepared: PreparedScene,
  fixed: boolean,
): FeatureCollection<Point> {
  return {
    type: "FeatureCollection",
    features: prepared.nodes
      .filter((node) => isPinned(scene, node) === fixed)
      .map((node) => {
        const selected = node.id === scene.selected;
        return {
          type: "Feature",
          id: node.id,
          geometry: {
            type: "Point",
            coordinates: [
              node.position?.longitude ?? 0,
              node.position?.latitude ?? 0,
            ],
          },
          properties: {
            id: node.id,
            selected,
            icon: `${node.protocol}-${markerState(node)}-${selected}`,
          },
        };
      }),
  };
}

export function linkData(
  scene: Scene,
  prepared: PreparedScene,
  /** The place of the group that holds a radio, for radios in a group. */
  groups: ReadonlyMap<string, Place> = new Map(),
): FeatureCollection<LineString | MultiLineString> {
  const isOpen = openLine(scene);
  return {
    type: "FeatureCollection",
    features: prepared.links.flatMap((link) => {
      const [from, to] = [link.transmitter, link.receiver].map(
        (id) => groups.get(id) ?? prepared.index.get(id)?.position,
      );
      if (!from || !to)
        throw new Error("A drawable link requires both positions.");
      // Two radios in one group have no line between them.
      if (from === to) return [];
      const mqtt = isMqttHop(link);
      const reference = scene.linkReferenceTime ?? Number.NaN;
      const age = (reference - Date.parse(link.observed_at ?? "")) / 1_000;
      const fadeSeconds = (link.freshness_seconds ?? 0) / 2;
      return {
        type: "Feature",
        id: link.id,
        properties: {
          id: link.id,
          owner: link.owner,
          strength: mqtt ? "mqtt" : lineStrength(link.snr_db),
          traced: evidenceKind(link.evidence) === "route",
          selected: isOpen(link),
          ...(Number.isFinite(age) && fadeSeconds > 0
            ? { fadeAfter: fadeSeconds - age, fadeSeconds }
            : {}),
        },
        geometry: shortestArcGeometry(from, to),
      };
    }),
  };
}

export function precisionData(scene: Scene): FeatureCollection<Polygon> {
  // The reported place is the middle, also when the marker is drawn beside it.
  const node = scene.nodes.find(
    (candidate) => candidate.id === scene.selected && hasPosition(candidate),
  );
  const radius = node?.position?.precision_m;
  const empty: FeatureCollection<Polygon> = {
    type: "FeatureCollection",
    features: [],
  };
  const bounds = node?.position?.precision_bounds;
  if (bounds) {
    if (
      ![bounds.west, bounds.south, bounds.east, bounds.north].every(
        Number.isFinite,
      ) ||
      bounds.west < -180 ||
      bounds.east > 180 ||
      bounds.south < -90 ||
      bounds.north > 90 ||
      bounds.west >= bounds.east ||
      bounds.south >= bounds.north
    )
      return empty;
    const south = Math.max(-85, Math.min(85, bounds.south));
    const north = Math.max(-85, Math.min(85, bounds.north));
    return {
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          properties: {},
          geometry: {
            type: "Polygon",
            coordinates: [
              [
                [bounds.west, south],
                [bounds.east, south],
                [bounds.east, north],
                [bounds.west, north],
                [bounds.west, south],
              ],
            ],
          },
        },
      ],
    };
  }
  if (
    !node?.position ||
    !radius ||
    !Number.isFinite(radius) ||
    radius <= 0 ||
    radius > 20_000_000
  )
    return empty;
  const latitude = (node.position.latitude * Math.PI) / 180;
  const longitude = (node.position.longitude * Math.PI) / 180;
  const angle = radius / 6_371_008.8;
  const coordinates: number[][] = [];
  for (let step = 0; step <= 64; step += 1) {
    const bearing = (step * Math.PI) / 32;
    const lat = Math.asin(
      Math.sin(latitude) * Math.cos(angle) +
        Math.cos(latitude) * Math.sin(angle) * Math.cos(bearing),
    );
    const lon =
      longitude +
      Math.atan2(
        Math.sin(bearing) * Math.sin(angle) * Math.cos(latitude),
        Math.cos(angle) - Math.sin(latitude) * Math.sin(lat),
      );
    coordinates.push([
      (lon * 180) / Math.PI,
      Math.max(-85, Math.min(85, (lat * 180) / Math.PI)),
    ]);
  }
  return {
    type: "FeatureCollection",
    features: [
      {
        type: "Feature",
        properties: {},
        geometry: { type: "Polygon", coordinates: [coordinates] },
      },
    ],
  };
}
