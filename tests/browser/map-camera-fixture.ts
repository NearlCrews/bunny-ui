import type { Position } from "geojson";
import { Map as MapLibre, type Point } from "maplibre-gl";
import type { Scene } from "../../apps/web/src/rendering/contracts";
import { createMap } from "../../apps/web/src/rendering/map";
import "../../apps/web/src/styles/themes/light.css";

const container = document.createElement("div");
const panel = document.createElement("div");
container.id = "map";
panel.id = "sheet";
document.body.append(container, panel);
const scene: Scene = {
  selected: "radio-0",
  showAllLinks: true,
  nodes: [11, 11.001, 11.002].map((longitude, i) => ({
    id: `radio-${i}`,
    name: `Fixture ${i}`,
    watched: false,
    protocol: "meshtastic",
    position: { longitude, latitude: 45 },
  })),
  links: [
    {
      id: "fixture-reception",
      transmitter: "radio-0",
      receiver: "radio-1",
      evidence: "local_reception",
      snr_db: 0,
    },
  ],
};

// Observe the production renderer's MapLibre instance without exposing it to app code.
const maps: MapLibre[] = [];
const addControl = MapLibre.prototype.addControl;
MapLibre.prototype.addControl = function (...args) {
  maps.push(this);
  return addControl.apply(this, args);
};
const renderer = createMap(
  container,
  scene,
  { select() {}, choose() {}, report() {} },
  "",
  96,
);
MapLibre.prototype.addControl = addControl;
const captured = maps[0];
if (!captured) throw new Error("MapLibre did not initialize the fixture map");
const map = captured;

function cover(height: number) {
  panel.style.height = `${height}px`;
  renderer.cover?.({
    left: 0,
    top: 0,
    right: 0,
    bottom:
      container.getBoundingClientRect().bottom -
      panel.getBoundingClientRect().top,
  });
}

function cameraError() {
  const selected = map.project([11, 45]);
  const rect = container.getBoundingClientRect();
  return Math.hypot(
    selected.x - rect.width / 2,
    selected.y - (panel.getBoundingClientRect().top - rect.top) / 2,
  );
}

// Measure the rendered collision box as well as the line geometry. A screen-space
// icon offset does not change the geographic feature returned by MapLibre.
function markerError(layer: string, at: Point) {
  function hit(dx: number, dy: number) {
    return (
      map.queryRenderedFeatures([at.x + dx, at.y + dy], { layers: [layer] })
        .length > 0
    );
  }
  if (!hit(0, 0)) return Infinity;
  function edge(dx: number, dy: number) {
    let inside = 0;
    let outside = 64;
    for (let i = 0; i < 9; i++) {
      const distance = (inside + outside) / 2;
      if (hit(dx * distance, dy * distance)) inside = distance;
      else outside = distance;
    }
    return inside;
  }
  return Math.hypot(edge(1, 0) - edge(-1, 0), edge(0, 1) - edge(0, -1)) / 2;
}

function point(position?: Position) {
  const [lng, lat] = position ?? [];
  if (lng === undefined || lat === undefined)
    throw new Error("Missing line endpoint");
  return map.project([lng, lat]);
}
function sample() {
  if (!map.getLayer("ht-clusters")) return null;
  const line = map
    .queryRenderedFeatures(undefined, {
      layers: [
        "ht-line-strong",
        "ht-line-good",
        "ht-line-unknown",
        "ht-line-faint",
      ],
    })
    .find((feature) => feature.geometry.type === "LineString");
  if (
    line?.geometry.type !== "LineString" ||
    !map.queryRenderedFeatures(undefined, { layers: ["ht-clusters"] }).length
  )
    return null;
  const coordinates = line.geometry.coordinates;
  return {
    zoom: map.getZoom(),
    selectedEndError: markerError("ht-fixed-markers", point(coordinates[0])),
    groupEndError: markerError("ht-clusters", point(coordinates.at(-1))),
    cameraError: cameraError(),
  };
}
const frames: NonNullable<ReturnType<typeof sample>>[] = [];
map.on("render", () => {
  const zoom = map.getZoom();
  if (
    map.isZooming() &&
    Math.abs(zoom - Math.round(zoom)) > 0.04 &&
    frames.length < 32 &&
    frames.at(-1)?.zoom !== zoom
  ) {
    const frame = sample();
    if (frame) frames.push(frame);
  }
});
const controls = {
  cover,
  cameraError,
  sample,
  frames,
  setZoom(zoom: number) {
    map.setZoom(zoom);
  },
};
declare global {
  interface Window {
    cameraFixture: typeof controls;
  }
}
window.cameraFixture = controls;
