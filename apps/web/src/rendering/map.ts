import type { FeatureCollection } from "geojson";
import {
  type ExpressionSpecification,
  type GeoJSONSource,
  type LayerSpecification,
  type LineLayerSpecification,
  Map as MapLibre,
  Marker,
  ScaleControl,
} from "maplibre-gl";
import { onUnitsChange, readUnits } from "../shared/unit-choice";
import { basemapPaint, themeBasemap } from "./basemap-colors";
import { rendererColors } from "./colors";
import type {
  LineOwner,
  Place,
  Renderer,
  RendererCallbacks,
  Scene,
} from "./contracts";
import { clusterGlyph, clusterSize, nodeGlyph } from "./glyphs";
import { coordinateGrid } from "./grid";
import { groupMeters, screenPixels } from "./grouping";
import { nameUnderPointer } from "./hover";
import { mqttDash, OWNER_COLORS, radioDash } from "./line-look";
import {
  LINK_CASING_WIDTH,
  RADIO_LINE_WIDTHS,
  routeWidthDelta,
} from "./link-signal";
import {
  aroundOwn,
  labelTop,
  linkData,
  offlineStyle,
  type ProjectedPoint,
  placeMapLabels,
  pointData,
  precisionData,
  rankMapLabels,
  type ScreenBox,
  shortestArcBounds,
  stepAside,
} from "./map-data";
import {
  BACKGROUND_FAILED,
  BACKGROUND_SHOWN,
  NO_BACKGROUND,
  stopped,
} from "./messages";
import { FrameProgress } from "./progress";
import { ROUTE_WIDTH_STOPS, routeWidth } from "./route-width";
import {
  isPinned,
  MAX_LATITUDE,
  type MarkerState,
  nodeLimit,
  prepareScene,
} from "./scene";
import "./map-bootstrap";
import "maplibre-gl/dist/maplibre-gl.css";

/** Every zoom level has groups, because the distance follows the zoom. */
const CLUSTER_MAX_ZOOM = 17;
const MAX_ZOOM = 18;
const FRAME_MAX_ZOOM = 14;
/** One own radio, or several in one place, still show what is around them. */
const OWN_MAX_ZOOM = 12;
const FRAME_PADDING = 70;
/** A mesh this small gets a new frame when more radios arrive. */
const FRAME_AGAIN_BELOW = 4;
const SELECT_MIN_ZOOM = 10;
/** The space that a marker which is never in a group keeps free. */
const PINNED_HALF = 12;
const EDGE_HIT_DESKTOP_PX = 8;
const EDGE_HIT_COARSE_PX = 16;

interface LabelMarkerEntry {
  marker: Marker;
  element: HTMLDivElement;
  text: HTMLElement;
  textValue: string;
  selected: boolean;
  top: number;
  state: MarkerState;
  longitude: number;
  latitude: number;
}

/** A group in the picture, where it is drawn. */
interface Group extends ProjectedPoint {
  total: number;
  longitude: number;
  latitude: number;
  half: number;
  place: Place;
}

/** Bottom to top. The lines of each owner lie directly above their own casing. */
const OWNERS: readonly LineOwner[] = ["other", "opened", "own"];
const MQTT_WIDTH = 3.8;
const overMqtt: ExpressionSpecification = ["==", ["get", "strength"], "mqtt"];
/** The width before the zoom counts. The open line is wider. */
const WIDTH: ExpressionSpecification = [
  "+",
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-type-assertion -- The compiler cannot count the spread pairs.
  [
    "match",
    ["get", "strength"],
    ...Object.entries({ mqtt: MQTT_WIDTH, ...RADIO_LINE_WIDTHS }).flat(),
    RADIO_LINE_WIDTHS.unknown,
  ] as unknown as ExpressionSpecification,
  ["case", ["get", "selected"], 2.5, 0],
];
/** How strong the lines stay while packets move above them. */
const CALM_LINES = 0.82;
const OLDEST_LINK_OPACITY = 0.72;
const LINK_CLOCK_MS = 60_000;
const lineLayers = OWNERS.map((owner) => `ht-line-${owner}`);
const markerLayers = ["ht-fixed-markers", "ht-nodes-markers", "ht-clusters"];
const markerStates: readonly MarkerState[] = ["own", "look", "fresh", "old"];
const clusterImage = "ht-cluster-";

/** A saved hop of a traced route is wider while more of the map is in view. */
const radioWidth = (routeWidth: number): ExpressionSpecification => [
  "+",
  WIDTH,
  ["case", ["get", "traced"], routeWidthDelta(routeWidth), 0],
];

const mapLineWidth = (casing = 0): ExpressionSpecification => [
  "interpolate",
  ["linear"],
  ["zoom"],
  ...ROUTE_WIDTH_STOPS.flatMap<number | ExpressionSpecification>(
    ({ zoom, width, mqttScale }) => [
      zoom,
      [
        "case",
        overMqtt,
        ["*", mqttScale, ["+", WIDTH, casing]],
        ["+", radioWidth(width), casing],
      ],
    ],
  ),
];

/**
 * The dashes of a radio line at a width, in line widths, which is how MapLibre
 * measures them. A pattern that each line chooses for itself has to add up to a
 * whole number, because MapLibre drops the rest. This also keeps the number of
 * patterns low: it stores each one that it has drawn, and has room for 34.
 */
function radioDashes(
  owner: LineOwner,
  width: ExpressionSpecification,
): ExpressionSpecification {
  const [painted = 0, clear = 0] = radioDash(owner, 0);
  const period = painted + clear;
  const most = Math.round(period / RADIO_LINE_WIDTHS.faint);
  const steps = Array.from({ length: most - 1 }, (_, step) => {
    const whole = most - step;
    const [dash = 0] = radioDash(owner, period / whole);
    // Sixty-fourths add up exactly.
    const mark = Math.round((dash * whole * 64) / period) / 64;
    return [period / (whole + 0.5), ["literal", [mark, whole - mark]]];
  });
  return ["step", width, ...steps.flat().slice(1)] as ExpressionSpecification;
}

/** The width grows with the zoom. The dashes change only at whole zooms, for the width there. */
function mapLineDash(owner: LineOwner): ExpressionSpecification {
  const dash = (radio: ExpressionSpecification): ExpressionSpecification => [
    "case",
    overMqtt,
    ["literal", mqttDash(1)],
    radio,
  ];
  // One dash that never ends on the screen. A short one would show its seams.
  if (owner === "own") return dash(["literal", [1_000]]);
  const at = (zoom: number): ExpressionSpecification =>
    dash(radioDashes(owner, radioWidth(routeWidth(zoom))));
  return ["step", ["zoom"], at(9), 10, at(10), 11, at(11)];
}

export function createMap(
  container: HTMLDivElement,
  initial: Scene,
  callbacks: RendererCallbacks,
  basemap: string | null | undefined,
  groupPixels: number,
): Renderer {
  let colors = rendererColors();
  let basemapColors = colors;
  let basemapLayers: LayerSpecification[] = [];
  const progress = new FrameProgress(callbacks.report);
  let scene = initial;
  let sceneArrivedAt = performance.now();
  let pausedAge = 0;
  let linkClock: ReturnType<typeof setTimeout> | undefined;
  let prepared = prepareScene(scene, "map");
  let loaded = false;
  let updatingGeneration: number | null = null;
  let external = Boolean(basemap);
  let fallback = false;
  let styleGeneration = 0;
  let appliedRevision = 0;
  let renderedRevision = 0;
  let appliedMessage = "";
  /** How many radios the first frame had. Null before it. */
  let framed: number | null = null;
  let framedReporter: string | undefined;
  /** The person moved the map, so no frame moves it again. */
  let moved = false;
  let selectionCamera: "pending" | "centered" | "free" = initial.selected
    ? "pending"
    : "free";
  let interaction = 0;
  let cameraMoving = false;
  let gridRequest = 0;
  let gridPending = false;
  let gridDescription = "";
  let clusterRadius = groupPixels;
  let regrouping = false;
  let groups: ReadonlyMap<number, Group> = new Map();
  let groupLayout = "";
  let drawnLayout: string | null = "";
  let drawnGroups = groups;
  let groupKey = "";
  let groupPlaces: ReadonlyMap<string, Place> = new Map();
  let displayed = { places: groupPlaces, groups: drawnGroups };
  let joinedGroups: { key: string } | null = null;
  let membership: {
    key: string;
    found: Promise<ReadonlyMap<string, number>>;
  } | null = null;
  let calm = false;
  const followers = new Set<(resting: boolean) => void>();
  const clusterImages = new Map<string, number>();
  const labelMarkers = new Map<string, LabelMarkerEntry>();
  const map = new MapLibre({
    container,
    center: [0, 0],
    zoom: 1,
    maxZoom: MAX_ZOOM,
    pitchWithRotate: false,
    dragRotate: false,
    fadeDuration: 0,
    attributionControl: {},
  });
  const scaleUnit = () => (readUnits().miles ? "imperial" : "metric");
  const scale = new ScaleControl({ unit: scaleUnit() });
  map.addControl(scale, "bottom-right");
  const stopUnits = onUnitsChange(() => scale.setUnit(scaleUnit()));
  map
    .getCanvas()
    .setAttribute(
      "aria-label",
      "Mesh geographic map. Use the arrow keys to move it, plus and minus to zoom, and Enter for more choices. The panel lists the same radios.",
    );

  function clearLabels(): void {
    for (const entry of labelMarkers.values()) entry.marker.remove();
    labelMarkers.clear();
  }

  function projectNearest(longitude: number, latitude: number): ProjectedPoint {
    let adjusted = longitude;
    if (typeof map.getCenter === "function") {
      const centerLng = map.getCenter().lng;
      while (adjusted - centerLng > 180) adjusted -= 360;
      while (adjusted - centerLng < -180) adjusted += 360;
    }
    return map.project([adjusted, latitude]);
  }

  function syncLabels(): void {
    if (
      typeof document === "undefined" ||
      !loaded ||
      progress.disposed ||
      progress.failed ||
      typeof map.project !== "function"
    )
      return;
    let eligibleIds: Set<string> | undefined;
    const obstacles: ScreenBox[] = [];
    if (typeof map.queryRenderedFeatures === "function") {
      eligibleIds = new Set<string>();
      for (const feature of map.queryRenderedFeatures(undefined, {
        layers: ["ht-nodes-markers"],
      })) {
        if (typeof feature.properties?.id === "string")
          eligibleIds.add(feature.properties.id);
      }
      for (const { x, y, half } of groups.values())
        obstacles.push({
          left: x - half,
          right: x + half,
          top: y - half,
          bottom: y + half,
        });
    }
    const canvas = map.getCanvas();
    const width = container.clientWidth || canvas.clientWidth || 1000;
    const height = container.clientHeight || canvas.clientHeight || 600;
    const padding = map.getPadding();
    const toolbar =
      container.parentElement?.querySelector(".renderer-controls");
    if (toolbar) {
      const frame = container.getBoundingClientRect();
      const controls = toolbar.getBoundingClientRect();
      obstacles.push({
        left: controls.left - frame.left,
        right: controls.right - frame.left,
        top: controls.top - frame.top,
        bottom: controls.bottom - frame.top,
      });
    }
    const ranked = rankMapLabels(scene, prepared, eligibleIds);
    const placed = placeMapLabels(
      ranked,
      projectNearest,
      { width, height, padding },
      obstacles,
    );
    const keep = new Set(placed.map((item) => item.id));
    for (const [id, entry] of labelMarkers) {
      if (!keep.has(id)) {
        entry.marker.remove();
        labelMarkers.delete(id);
      }
    }
    for (const item of placed) {
      const existing = labelMarkers.get(item.id);
      const offset: [number, number] = [0, labelTop(item)];
      if (existing) {
        if (existing.textValue !== item.text) {
          existing.text.textContent = item.text;
          existing.textValue = item.text;
        }
        if (existing.selected !== item.selected) {
          existing.element.dataset.selected = String(item.selected);
          existing.selected = item.selected;
        }
        if (existing.top !== offset[1]) {
          existing.marker.setOffset(offset);
          existing.top = offset[1];
        }
        if (existing.state !== item.state) {
          existing.element.dataset.state = item.state;
          existing.state = item.state;
        }
        if (
          existing.longitude !== item.longitude ||
          existing.latitude !== item.latitude
        ) {
          existing.marker.setLngLat([item.longitude, item.latitude]);
          existing.longitude = item.longitude;
          existing.latitude = item.latitude;
        }
        continue;
      }
      const element = document.createElement("div");
      element.className = "renderer-map-label";
      element.style.pointerEvents = "none";
      element.setAttribute("aria-hidden", "true");
      element.dataset.nodeId = item.id;
      element.dataset.selected = String(item.selected);
      element.dataset.state = item.state;
      const text = document.createElement("bdi");
      text.textContent = item.text;
      element.append(text);
      const marker = new Marker({
        element,
        anchor: "top",
        offset,
      })
        .setLngLat([item.longitude, item.latitude])
        .addTo(map);
      labelMarkers.set(item.id, {
        marker,
        element,
        text,
        textValue: item.text,
        selected: item.selected,
        top: offset[1],
        state: item.state,
        longitude: item.longitude,
        latitude: item.latitude,
      });
    }
  }

  function takeCamera(): void {
    moved = true;
    selectionCamera = "free";
    interaction++;
  }

  function centerSelected(): void {
    if (selectionCamera !== "pending") return;
    const place = prepared.nodes.find(
      ({ id }) => id === scene.selected,
    )?.position;
    if (!place) return;
    selectionCamera = "centered";
    moved = true;
    map.jumpTo({
      center: [place.longitude, place.latitude],
      zoom: Math.max(SELECT_MIN_ZOOM, map.getZoom()),
    });
  }

  /** The open connection, or the own radios and those that they hear directly. */
  function nearby(): Scene["nodes"] {
    const line = scene.links.find((link) => link.id === scene.selectedLink);
    const ends = prepared.nodes.filter(
      ({ id }) => id === line?.transmitter || id === line?.receiver,
    );
    if (ends.length) return ends;
    if (prepared.nodes.some((node) => node.own))
      return aroundOwn(prepared.nodes);
    const watched = prepared.nodes.filter((node) => node.watched);
    return watched.length ? watched : prepared.nodes;
  }

  function frameNodes(targets: Scene["nodes"], maxZoom = FRAME_MAX_ZOOM): void {
    const bounds = shortestArcBounds(
      targets.flatMap((node) => (node.position ? [node.position] : [])),
    );
    if (!bounds) {
      map.jumpTo({ center: [0, 0], zoom: 1 });
      return;
    }
    const { top, right, bottom, left } = map.getPadding();
    // A frame that is larger than the clear part would not fit at all.
    const room = Math.min(
      container.clientWidth - (left ?? 0) - (right ?? 0),
      container.clientHeight - (top ?? 0) - (bottom ?? 0),
    );
    map.fitBounds(bounds, {
      padding: Math.min(FRAME_PADDING, Math.max(0, room / 4)),
      maxZoom,
      duration: 0,
    });
  }

  /** Moves the map only when one of these radios is not in its clear part. */
  function reveal(ids: ReadonlySet<string>): void {
    if (!loaded || progress.disposed || progress.failed) return;
    const targets = prepared.nodes.filter((node) => ids.has(node.id));
    const { top, right, bottom, left } = map.getPadding();
    const hidden = targets.some((node) => {
      if (!node.position) return false;
      const { x, y } = projectNearest(
        node.position.longitude,
        node.position.latitude,
      );
      return (
        x < (left ?? 0) ||
        y < (top ?? 0) ||
        x > container.clientWidth - (right ?? 0) ||
        y > container.clientHeight - (bottom ?? 0)
      );
    });
    if (hidden) {
      takeCamera();
      frameNodes(targets);
    }
  }

  function fallbackBasemap(): void {
    if (!external || progress.disposed || progress.failed) return;
    external = false;
    fallback = true;
    loaded = false;
    styleGeneration += 1;
    updatingGeneration = null;
    appliedRevision = 0;
    renderedRevision = 0;
    clearLabels();
    progress.request();
    setOfflineStyle();
  }
  const styleTimeout = setTimeout(fallbackBasemap, 10_000);

  function setOfflineStyle(): void {
    basemapColors = colors;
    basemapLayers = [];
    map.setStyle(offlineStyle(colors), { diff: false });
  }

  function recolorBasemap(): void {
    if (basemapColors === colors) return;
    basemapColors = colors;
    if (!external) {
      map.setPaintProperty("canvas", "background-color", colors.land);
      map.setPaintProperty("coordinate-grid", "line-color", colors.outline);
    } else {
      for (const layer of basemapLayers) {
        const paint = basemapPaint(layer, colors);
        for (const property of Object.keys(paint) as (keyof typeof paint)[]) {
          map.setPaintProperty(layer.id, property, paint[property]);
        }
      }
    }
  }

  function drawImages(write: (id: string, image: ImageData) => void): void {
    for (const protocol of ["meshtastic", "meshcore"])
      for (const state of markerStates)
        for (const selected of [false, true])
          write(
            `${protocol}-${state}-${selected}`,
            nodeGlyph(colors, protocol, state, selected),
          );
    for (const [id, total] of clusterImages)
      write(id, clusterGlyph(colors, total));
  }

  /** Move to the newest distance. A slider asks faster than the groups follow. */
  async function regroup(): Promise<void> {
    if (regrouping) return;
    regrouping = true;
    const generation = styleGeneration;
    try {
      for (let applied = -1; applied !== clusterRadius; ) {
        if (progress.disposed || !loaded || generation !== styleGeneration)
          break;
        applied = clusterRadius;
        await (map.getSource("ht-nodes") as GeoJSONSource).setClusterOptions({
          cluster: true,
          clusterRadius: applied,
          clusterMaxZoom: CLUSTER_MAX_ZOOM,
        });
      }
    } catch {
      if (!progress.disposed && generation === styleGeneration)
        progress.fail("The groups on the map could not change. Try again.");
    } finally {
      regrouping = false;
    }
  }

  /**
   * Find the groups in the picture. Their place is only the middle of the radios
   * inside, so a group moves aside for a radio that must stay visible.
   */
  function findGroups(inMotion = false): void {
    let pinned: ProjectedPoint[] | undefined;
    const found = new Map<number, Group>();
    const seen: string[] = [];
    const positions: string[] = [];
    for (const { properties, geometry } of map.queryRenderedFeatures(
      undefined,
      { layers: ["ht-cluster-centers"] },
    )) {
      const id = Number(properties.cluster_id);
      if (geometry.type !== "Point" || found.has(id)) continue;
      const [longitude = 0, latitude = 0] = geometry.coordinates;
      const projected = projectNearest(longitude, latitude);
      if (!Number.isFinite(projected.x) || !Number.isFinite(projected.y))
        continue;
      const total = Number(properties.point_count);
      const half = clusterSize(total) / 2 + 2;
      const before = groups.get(id);
      let place: Place = { longitude, latitude };
      if (
        inMotion &&
        before?.longitude === longitude &&
        before.latitude === latitude &&
        before.total === total
      ) {
        // The icon and its lines travel together until the gesture ends.
        place = before.place;
      } else {
        pinned ??= prepared.nodes.flatMap((node) =>
          node.position && isPinned(scene, node)
            ? [projectNearest(node.position.longitude, node.position.latitude)]
            : [],
        );
        const [dx, dy] = stepAside(projected, half + PINNED_HALF, pinned);
        if (dx || dy) {
          const { lng, lat } = map.unproject([
            projected.x + dx,
            projected.y + dy,
          ]);
          place = { longitude: lng, latitude: lat };
        }
      }
      found.set(id, {
        ...projectNearest(place.longitude, place.latitude),
        longitude,
        latitude,
        half,
        total,
        place,
      });
      seen.push(`${id} ${total} ${longitude} ${latitude}`);
      positions.push(
        `${id} ${total} ${place.longitude.toFixed(7)} ${place.latitude.toFixed(7)}`,
      );
    }
    groups = found;
    groupKey = seen.sort().join();
    groupLayout = positions.sort().join();
  }

  /** Lines and their group symbols change together when the same source tiles are drawn. */
  function connections(
    current: Scene,
    next: typeof prepared,
  ): FeatureCollection {
    const data: FeatureCollection = linkData(current, next, groupPlaces);
    for (const [id, { place, total }] of drawnGroups) {
      data.features.push({
        type: "Feature",
        properties: { id, cluster_id: id, point_count: total },
        geometry: {
          type: "Point",
          coordinates: [place.longitude, place.latitude],
        },
      });
    }
    return data;
  }

  /** Which group in the picture holds each radio. */
  function members(): Promise<ReadonlyMap<string, number>> {
    const key = `${styleGeneration} ${appliedRevision} ${clusterRadius} ${groupKey}`;
    if (membership?.key === key) return membership.found;
    const nodes = map.getSource("ht-nodes") as GeoJSONSource;
    const found = Promise.all(
      [...groups.keys()].map(async (id) => {
        const leaves = await nodes.getClusterLeaves(id, nodeLimit, 0);
        return leaves.map(
          ({ properties }) => [String(properties?.id), id] as const,
        );
      }),
    ).then((entries) => new Map(entries.flat()));
    const current = { key, found };
    membership = current;
    // The groups changed in the meantime. The next picture asks again.
    found.catch(() => {
      if (membership === current) membership = null;
    });
    return found;
  }

  /** A line ends at the group that holds its radio, not at an empty place. */
  async function joinLines(): Promise<void> {
    const generation = styleGeneration;
    const revision = appliedRevision;
    if (revision !== progress.revision) return;
    const key = `${generation} ${revision} ${clusterRadius} ${groupKey} ${groupLayout}`;
    if (key === joinedGroups?.key) return;
    const join = { key };
    joinedGroups = join;
    try {
      const holders = groups;
      const places = new Map<string, Place>();
      if (holders.size)
        for (const [id, group] of await members()) {
          const place = holders.get(group)?.place;
          if (place) places.set(id, place);
        }
      if (
        progress.disposed ||
        generation !== styleGeneration ||
        revision !== progress.revision ||
        join !== joinedGroups ||
        (drawnLayout === groupLayout &&
          displayed.places === groupPlaces &&
          samePlaces(places))
      )
        return;
      groupPlaces = places;
      drawnGroups = holders;
      drawnLayout = groupLayout;
      await (map.getSource("ht-links") as GeoJSONSource).setData(
        connections(scene, prepared),
      );
      if (
        join === joinedGroups &&
        revision === progress.revision &&
        !progress.disposed
      ) {
        displayed = { places, groups: holders };
        tellFollowers(true);
      }
    } catch {
      // The groups changed in the meantime. The next picture asks again.
      if (join === joinedGroups) {
        joinedGroups = null;
        drawnLayout = null;
      }
    }
  }

  const samePlaces = (places: ReadonlyMap<string, Place>): boolean =>
    places.size === groupPlaces.size &&
    [...places].every(([id, place]) => {
      const known = groupPlaces.get(id);
      return (
        known?.longitude === place.longitude &&
        known.latitude === place.latitude
      );
    });

  function setCalm(): void {
    // Keep the casing opaque so the line still contrasts against a known background.
    const maximum = calm ? CALM_LINES : 1;
    const elapsed =
      (scene.liveLinkAges ? performance.now() - sceneArrivedAt : pausedAge) /
      1000;
    const ageOpacity: ExpressionSpecification = [
      "max",
      OLDEST_LINK_OPACITY,
      [
        "-",
        1,
        [
          "*",
          1 - OLDEST_LINK_OPACITY,
          ["/", ["-", elapsed, ["get", "fadeAfter"]], ["get", "fadeSeconds"]],
        ],
      ],
    ];
    const forced =
      typeof matchMedia === "function" &&
      matchMedia("(forced-colors: active)").matches;
    const aged = Number.isFinite(scene.linkReferenceTime);
    const opacity: ExpressionSpecification | number =
      forced || !(aged || calm)
        ? 1
        : ([
            "case",
            // Color is the only sign of whose dots over MQTT these are.
            ["any", ["get", "selected"], overMqtt],
            1,
            ...(aged
              ? [
                  ["has", "fadeAfter"],
                  ["min", maximum, ageOpacity],
                ]
              : []),
            maximum,
          ] as unknown as ExpressionSpecification);
    for (const id of lineLayers)
      map.setPaintProperty(id, "line-opacity", opacity);
  }

  function tickLinkClock(): void {
    clearTimeout(linkClock);
    linkClock = undefined;
    if (!scene.liveLinkAges || !loaded || progress.disposed || progress.failed)
      return;
    linkClock = setTimeout(() => {
      if (!progress.disposed && !progress.failed && loaded) setCalm();
      tickLinkClock();
    }, LINK_CLOCK_MS);
  }

  function tellFollowers(resting: boolean): void {
    for (const listener of followers) listener(resting);
  }

  function reportGroups(): void {
    if (!callbacks.grouped || !loaded || progress.disposed || progress.failed)
      return;
    const zoom = map.getZoom();
    callbacks.grouped({
      groups: groups.size,
      pixels: screenPixels(clusterRadius, zoom),
      meters: groupMeters(clusterRadius, zoom, map.getCenter().lat),
    });
  }

  function updateGrid(): void {
    if (external || progress.disposed || progress.failed) return;
    const source = map.getSource<GeoJSONSource>("coordinate-grid");
    if (!source) return;
    const bounds = map.getBounds();
    const grid = coordinateGrid({
      west: bounds.getWest(),
      east: bounds.getEast(),
      south: bounds.getSouth(),
      north: bounds.getNorth(),
    });
    const request = ++gridRequest;
    const generation = styleGeneration;
    gridPending = true;
    void source
      .setData(grid.data)
      .then(() => {
        if (
          progress.disposed ||
          generation !== styleGeneration ||
          request !== gridRequest
        )
          return;
        gridDescription = grid.description;
        gridPending = false;
        map.triggerRepaint();
      })
      .catch(() => {
        if (
          !progress.disposed &&
          generation === styleGeneration &&
          request === gridRequest
        )
          progress.fail(stopped("map"));
      });
  }

  async function apply(): Promise<void> {
    if (
      !loaded ||
      updatingGeneration === styleGeneration ||
      progress.disposed ||
      progress.failed
    )
      return;
    const generation = styleGeneration;
    updatingGeneration = generation;
    try {
      while (
        loaded &&
        !progress.disposed &&
        !progress.failed &&
        generation === styleGeneration &&
        appliedRevision !== progress.revision
      ) {
        const revision = progress.revision;
        const current = scene;
        const next = prepareScene(current, "map");
        const data: [string, FeatureCollection][] = [
          ["ht-nodes", pointData(current, next, false)],
          ["ht-fixed", pointData(current, next, true)],
          ["ht-links", connections(current, next)],
          ["ht-precision", precisionData(current)],
        ];
        await Promise.all(
          data.map(([id, features]) =>
            (map.getSource(id) as GeoJSONSource).setData(features),
          ),
        );
        if (
          progress.disposed ||
          progress.failed ||
          generation !== styleGeneration
        )
          return;
        if (revision !== progress.revision) continue;
        prepared = next;
        appliedRevision = revision;
        appliedMessage = [
          ...(fallback ? [BACKGROUND_FAILED] : []),
          external ? BACKGROUND_SHOWN : NO_BACKGROUND,
          next.message,
        ].join(" ");
        if (
          !moved &&
          (framed === null ||
            (next.nodes.length > framed && framed < FRAME_AGAIN_BELOW))
        ) {
          frameNodes(nearby());
          framed = next.nodes.length;
        }
        centerSelected();
        if (current.focusedReporter !== framedReporter) {
          framedReporter = current.focusedReporter;
          if (framedReporter && next.links.length)
            reveal(
              new Set(
                next.links.flatMap(({ transmitter, receiver }) => [
                  transmitter,
                  receiver,
                ]),
              ),
            );
        }
        map.triggerRepaint();
      }
    } catch {
      if (generation === styleGeneration && !progress.disposed)
        progress.fail(stopped("map"));
    } finally {
      if (updatingGeneration === generation) updatingGeneration = null;
    }
  }

  const styleLoad = map.on("style.load", () => {
    if (progress.disposed || progress.failed) return;
    try {
      recolorBasemap();
      clusterImages.clear();
      joinedGroups = null;
      drawImages((id, image) => map.addImage(id, image, { pixelRatio: 2 }));
      map.setMissingStyleImageResolver((id) => {
        // Requests held by a replaced style can arrive before the next one is set up.
        if (!loaded || progress.disposed || !id.startsWith(clusterImage))
          return;
        const total = Number(id.slice(clusterImage.length));
        if (!Number.isSafeInteger(total) || total < 1 || total > nodeLimit)
          return;
        if (!map.hasImage(id)) {
          map.addImage(id, clusterGlyph(colors, total), { pixelRatio: 2 });
          clusterImages.set(id, total);
        }
      });
      const empty: FeatureCollection = {
        type: "FeatureCollection",
        features: [],
      };
      map.addSource("ht-nodes", {
        type: "geojson",
        data: empty,
        promoteId: "id",
        cluster: true,
        clusterRadius,
        clusterMaxZoom: CLUSTER_MAX_ZOOM,
      });
      for (const id of ["ht-fixed", "ht-links", "ht-precision"])
        map.addSource(id, { type: "geojson", data: empty, promoteId: "id" });
      map.addLayer({
        id: "ht-precision-fill",
        type: "fill",
        source: "ht-precision",
        paint: { "fill-color": colors.selected, "fill-opacity": 0.08 },
      });
      map.addLayer({
        id: "ht-precision-outline",
        type: "line",
        source: "ht-precision",
        paint: {
          // Neutral, because the dashed lines of the open radio have the selection color.
          "line-color": colors.stale,
          "line-width": 1.5,
          "line-dasharray": [3, 2],
        },
      });
      for (const owner of OWNERS) {
        const line = (id: string, paint: LineLayerSpecification["paint"]) =>
          map.addLayer({
            id,
            type: "line",
            source: "ht-links",
            filter: ["==", ["get", "owner"], owner],
            layout: {
              "line-cap": "round",
              // Among the lines of one owner, dots lie lowest and the open line on top.
              "line-sort-key": [
                "case",
                ["get", "selected"],
                99,
                overMqtt,
                0,
                WIDTH,
              ],
            },
            paint,
          });
        // The solid edge keeps a line visible, and whole, over any tile.
        line(`ht-edge-${owner}`, {
          "line-color": colors.backplate,
          "line-width": mapLineWidth(LINK_CASING_WIDTH),
        });
        line(`ht-line-${owner}`, {
          "line-color": colors[OWNER_COLORS[owner]],
          "line-width": mapLineWidth(),
          "line-dasharray": mapLineDash(owner),
        });
      }
      map.addLayer({
        id: "ht-nodes-markers",
        type: "symbol",
        source: "ht-nodes",
        filter: ["!", ["has", "point_count"]],
        layout: {
          "icon-image": ["get", "icon"],
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
        },
      });
      // Query the clustering worker's visible groups without drawing a second marker.
      map.addLayer({
        id: "ht-cluster-centers",
        type: "circle",
        source: "ht-nodes",
        filter: ["has", "point_count"],
        paint: { "circle-opacity": 0 },
      });
      map.addLayer({
        id: "ht-clusters",
        type: "symbol",
        source: "ht-links",
        filter: ["has", "point_count"],
        layout: {
          "icon-image": [
            "concat",
            clusterImage,
            ["to-string", ["get", "point_count"]],
          ],
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
        },
      });
      map.addLayer({
        id: "ht-fixed-markers",
        type: "symbol",
        source: "ht-fixed",
        filter: ["!", ["has", "point_count"]],
        layout: {
          "icon-image": ["get", "icon"],
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
          "symbol-sort-key": ["case", ["==", ["get", "selected"], true], 1, 0],
        },
      });
      loaded = true;
      if (calm || Number.isFinite(scene.linkReferenceTime)) setCalm();
      tickLinkClock();
      updateGrid();
      void apply();
    } catch {
      progress.fail(stopped("map"));
    }
  });

  const render = map.on("render", () => {
    if (
      !progress.disposed &&
      !progress.failed &&
      appliedRevision === progress.revision
    ) {
      renderedRevision = appliedRevision;
      if (loaded && cameraMoving) {
        findGroups(true);
        void joinLines();
      }
    }
  });
  const idle = map.on("idle", () => {
    if (progress.disposed || progress.failed) return;
    if (
      !loaded ||
      updatingGeneration === styleGeneration ||
      gridPending ||
      renderedRevision !== progress.revision
    )
      return;
    findGroups();
    syncLabels();
    reportGroups();
    void joinLines();
    tellFollowers(true);
    progress.frame(
      renderedRevision,
      prepared.links.length,
      prepared.nodes.length,
      map.getCanvas().getContext("webgl2"),
      `${appliedMessage} ${external ? "" : gridDescription}`.trim(),
      undefined,
      prepared,
    );
    if (!progress.failed) clearTimeout(styleTimeout);
    if (clusterImages.size > 512) {
      const visible = new Set(
        map
          .queryRenderedFeatures(undefined, { layers: ["ht-clusters"] })
          .map((feature) => `${clusterImage}${feature.properties.point_count}`),
      );
      for (const id of clusterImages.keys()) {
        if (!visible.has(id)) {
          if (map.hasImage(id)) map.removeImage(id);
          clusterImages.delete(id);
        }
      }
    }
  });

  function pickNode(id: string): void {
    if (id === scene.selected) {
      selectionCamera = "pending";
      centerSelected();
    }
    callbacks.select(id);
  }

  async function pick(point: { x: number; y: number }): Promise<void> {
    if (!loaded || progress.failed || progress.disposed) return;
    const revision = progress.revision;
    const request = ++interaction;
    const coarse =
      typeof matchMedia === "function" &&
      matchMedia("(pointer: coarse)").matches;
    const radius = coarse ? 22 : 12;
    const features = map.queryRenderedFeatures(
      [
        [point.x - radius, point.y - radius],
        [point.x + radius, point.y + radius],
      ],
      { layers: markerLayers },
    );
    const ids = new Set<string>();
    for (const feature of features)
      if (typeof feature.properties.id === "string")
        ids.add(feature.properties.id);
    const cluster = features.find(
      (feature) => typeof feature.properties.cluster_id === "number",
    );
    if (coarse && cluster && ids.size === 1) {
      const fixed = map.queryRenderedFeatures([point.x, point.y], {
        layers: ["ht-fixed-markers"],
      })[0]?.properties.id;
      if (typeof fixed === "string" && ids.has(fixed)) {
        pickNode(fixed);
        return;
      }
    }
    if (!ids.size && !cluster) {
      const edgeRadius = coarse ? EDGE_HIT_COARSE_PX : EDGE_HIT_DESKTOP_PX;
      const edgeFeatures = map.queryRenderedFeatures(
        [
          [point.x - edgeRadius, point.y - edgeRadius],
          [point.x + edgeRadius, point.y + edgeRadius],
        ],
        { layers: lineLayers },
      );
      const hit = edgeFeatures.find(
        (feature) => typeof feature.properties?.id === "string",
      );
      const linkId = hit?.properties?.id;
      if (
        typeof linkId === "string" &&
        prepared.links.some((link) => link.id === linkId)
      ) {
        callbacks.selectLink?.(linkId);
      } else callbacks.empty?.({ x: point.x, y: point.y });
      return;
    }
    try {
      if (cluster && cluster.geometry.type === "Point") {
        const source = map.getSource("ht-nodes") as GeoJSONSource;
        if (!ids.size) {
          const id = Number(cluster.properties.cluster_id);
          const group = displayed.groups.get(id);
          const zoom = await source.getClusterExpansionZoom(id);
          if (
            !progress.disposed &&
            revision === progress.revision &&
            request === interaction
          ) {
            takeCamera();
            map.jumpTo({
              center: [
                group?.longitude ?? cluster.geometry.coordinates[0] ?? 0,
                group?.latitude ?? cluster.geometry.coordinates[1] ?? 0,
              ],
              zoom,
            });
          }
          return;
        }
        const leaves = await source.getClusterLeaves(
          cluster.properties.cluster_id as number,
          nodeLimit,
          0,
        );
        for (const leaf of leaves)
          if (typeof leaf.properties?.id === "string")
            ids.add(leaf.properties.id);
      }
      if (
        progress.disposed ||
        revision !== progress.revision ||
        request !== interaction
      )
        return;
      const candidates = prepared.nodes.filter((node) => ids.has(node.id));
      if (candidates.length === 1 && candidates[0]) pickNode(candidates[0].id);
      else if (candidates.length > 1) callbacks.choose(candidates);
    } catch {
      // A rendered group can disappear before the worker handles the tap.
    }
  }
  const click = map.on("click", (event) => {
    void pick(event.point);
  });
  let touchMenu = false;
  const touchStart = map.on("touchstart", () => {
    touchMenu = false;
  });
  const touchEnd = map.on("touchend", ({ originalEvent }) => {
    // Releasing a long press must not activate the choice under that finger.
    if (touchMenu) originalEvent.preventDefault();
  });
  const contextmenu = map.on("contextmenu", (event) => {
    if (!loaded || progress.failed || progress.disposed) return;
    event.originalEvent.preventDefault();
    touchMenu = !event.originalEvent.isTrusted;
    callbacks.open?.({ x: event.point.x, y: event.point.y });
  });
  // The library moves and zooms by keyboard. Enter offers what a press offers.
  function openFromKeyboard(event: KeyboardEvent): void {
    if (event.key !== "Enter" || !loaded || progress.failed) return;
    event.preventDefault();
    const { x, y } = map.project(map.getCenter());
    callbacks.open?.({ x, y });
  }
  map.getCanvas().addEventListener("keydown", openFromKeyboard);
  const stopNames = nameUnderPointer(map, {
    ready: () => loaded && !progress.failed && !progress.disposed,
    radio: (id) => prepared.nodes.find((node) => node.id === id),
    labelled: (id) => labelMarkers.has(id),
    group: (id) => displayed.groups.get(id),
    layers: markerLayers,
  });
  const moving = map.on("move", () => tellFollowers(false));
  const started = map.on("movestart", (event) => {
    cameraMoving = true;
    if ((event as { originalEvent?: Event }).originalEvent) takeCamera();
  });
  const rested = map.on("moveend", () => {
    cameraMoving = false;
    updateGrid();
    if (!loaded || progress.disposed || progress.failed) return;
    findGroups();
    syncLabels();
    reportGroups();
    void joinLines();
  });
  const error = map.on("error", () => {
    if (external) fallbackBasemap();
    else progress.fail(stopped("map"));
  });
  const contextLost = map.on("webglcontextlost", () =>
    progress.fail(stopped("map")),
  );
  const resize = new ResizeObserver(() => {
    if (!progress.disposed && !progress.failed) map.resize();
  });
  resize.observe(container);
  if (basemap) {
    map.setStyle(basemap, {
      transformStyle: (_previous, style) => {
        basemapColors = colors;
        const themed = themeBasemap(style, colors);
        basemapLayers = themed.layers;
        return themed;
      },
    });
  } else setOfflineStyle();

  return {
    overlay: {
      mount: (canvas) => map.getCanvas().after(canvas),
      async places(ids) {
        const places = new Map<string, Place>();
        for (const node of prepared.nodes) {
          if (!ids.has(node.id) || !node.position) continue;
          const { longitude, latitude } = node.position;
          places.set(
            node.id,
            displayed.places.get(node.id) ?? {
              longitude,
              latitude,
            },
          );
        }
        return places;
      },
      project: ({ longitude, latitude }) => projectNearest(longitude, latitude),
      zoomLevel: () => map.getZoom(),
      follow(listener) {
        followers.add(listener);
        return () => followers.delete(listener);
      },
      calm(on) {
        if (on === calm) return;
        calm = on;
        if (loaded && !progress.disposed && !progress.failed) setCalm();
      },
      reveal,
    },
    update(next) {
      if (next === scene || progress.disposed || progress.failed) return;
      const { selected: previous, selectedLink: previousLink } = scene;
      const clockChanged = next.liveLinkAges !== scene.liveLinkAges;
      if (next.linkReferenceTime !== scene.linkReferenceTime) {
        sceneArrivedAt = performance.now();
        pausedAge = 0;
      } else if (clockChanged) {
        if (next.liveLinkAges) sceneArrivedAt = performance.now() - pausedAge;
        else pausedAge = performance.now() - sceneArrivedAt;
      }
      scene = next;
      if (loaded) setCalm();
      if (clockChanged) tickLinkClock();
      progress.request();
      interaction += 1;
      // A radio stays selected behind one of its lines, and comes back when that closes.
      if (previous !== next.selected || (previousLink && !next.selectedLink))
        selectionCamera = next.selected ? "pending" : "free";
      const line =
        previousLink !== next.selectedLink &&
        next.links.find((link) => link.id === next.selectedLink);
      if (line) {
        takeCamera();
        reveal(new Set([line.transmitter, line.receiver]));
      }
      void apply();
    },
    recolor() {
      if (progress.disposed || progress.failed) return;
      colors = rendererColors();
      if (!loaded) return;
      recolorBasemap();
      map.setPaintProperty("ht-precision-fill", "fill-color", colors.selected);
      map.setPaintProperty("ht-precision-outline", "line-color", colors.stale);
      for (const owner of OWNERS) {
        map.setPaintProperty(
          `ht-edge-${owner}`,
          "line-color",
          colors.backplate,
        );
        map.setPaintProperty(
          `ht-line-${owner}`,
          "line-color",
          colors[OWNER_COLORS[owner]],
        );
      }
      if (calm || Number.isFinite(scene.linkReferenceTime)) setCalm();
      drawImages((id, image) => map.updateImage(id, image));
    },
    zoom(direction) {
      takeCamera();
      if (!progress.failed) map.jumpTo({ zoom: map.getZoom() + direction });
    },
    pan(horizontal, vertical) {
      takeCamera();
      if (!progress.failed)
        map.panBy([horizontal * 100, vertical * 100], { duration: 0 });
    },
    reset() {
      takeCamera();
      if (!progress.failed) frameNodes(prepared.nodes);
    },
    frameOwn() {
      takeCamera();
      if (!progress.failed)
        frameNodes(
          prepared.nodes.filter((node) => node.own),
          OWN_MAX_ZOOM,
        );
    },
    center(point) {
      takeCamera();
      if (!progress.failed)
        map.jumpTo({ center: map.unproject([point.x, point.y]) });
    },
    locate(point) {
      const { lng, lat } = map.unproject([point.x, point.y]);
      // The map repeats the world, and a place has one longitude. Six digits are 0.1 m.
      const longitude = ((((lng + 180) % 360) + 360) % 360) - 180;
      return {
        longitude: Number(longitude.toFixed(6)),
        latitude: Number(
          Math.min(MAX_LATITUDE, Math.max(-MAX_LATITUDE, lat)).toFixed(6),
        ),
      };
    },
    group(pixels) {
      if (progress.disposed || progress.failed || pixels === clusterRadius)
        return;
      clusterRadius = pixels;
      interaction++;
      joinedGroups = null;
      membership = null;
      void regroup();
      reportGroups();
    },
    cover(edges) {
      if (progress.disposed || progress.failed) return;
      const previous = map.getPadding();
      if (
        edges.left === previous.left &&
        edges.top === previous.top &&
        edges.bottom === previous.bottom &&
        edges.right === previous.right
      )
        return;
      const clear: [number, number] = [
        (edges.left + container.clientWidth - edges.right) / 2,
        (edges.top + container.clientHeight - edges.bottom) / 2,
      ];
      // Preserve a person's pan. A selected radio stays centered as the sheet changes.
      map.jumpTo(
        selectionCamera === "free" && (framed !== null || moved)
          ? { center: map.unproject(clear), padding: edges }
          : { padding: edges },
      );
    },
    dispose() {
      if (progress.disposed) return;
      progress.dispose();
      stopUnits();
      stopNames();
      followers.clear();
      interaction += 1;
      clearTimeout(styleTimeout);
      clearTimeout(linkClock);
      clearLabels();
      map.getCanvas().removeEventListener("keydown", openFromKeyboard);
      resize.disconnect();
      for (const subscription of [
        styleLoad,
        render,
        idle,
        moving,
        click,
        touchStart,
        touchEnd,
        contextmenu,
        error,
        contextLost,
        started,
        rested,
      ])
        subscription.unsubscribe();
      map.setMissingStyleImageResolver(null);
      map.remove();
    },
  };
}
