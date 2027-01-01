import {
  createExpression,
  latest,
  type StylePropertySpecification,
} from "@maplibre/maplibre-gl-style-spec";
import type { FeatureCollection } from "geojson";
import type {
  LayerSpecification,
  StyleSpecification,
  TransformStyleFunction,
} from "maplibre-gl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RendererColors } from "./colors";
import type { RenderState, Scene } from "./contracts";
import { BACKGROUND_FAILED } from "./messages";

const container = { clientWidth: 1000, clientHeight: 600 } as HTMLDivElement;

const mocks = vi.hoisted(() => {
  interface MockFeature {
    properties: Record<string, unknown>;
    geometry: { type: string; coordinates: number[] };
  }

  interface MockLayer {
    id: string;
    type: LayerSpecification["type"];
    layout?: unknown;
    paint?: object;
  }

  class MockMarker {
    static instances: MockMarker[] = [];
    element: {
      className: string;
      style: Record<string, string>;
      dataset: Record<string, string>;
      children: Array<{ textContent: string }>;
      attributes: Record<string, string>;
    };
    offset: [number, number] | undefined;
    lngLat: [number, number] | undefined;
    added = false;
    removed = false;
    constructor(options: {
      element: MockMarker["element"];
      offset?: [number, number];
    }) {
      this.element = options.element;
      this.offset = options.offset;
      MockMarker.instances.push(this);
    }
    setLngLat(coords: [number, number]) {
      this.lngLat = coords;
      return this;
    }
    setOffset(offset: [number, number]) {
      this.offset = offset;
      return this;
    }
    addTo() {
      this.added = true;
      return this;
    }
    remove() {
      this.removed = true;
    }
  }

  class MockMap {
    static instances: MockMap[] = [];
    generation = -1;
    plans: Promise<void>[] = [];
    context: unknown;
    sources = new globalThis.Map<
      string,
      {
        setData: ReturnType<typeof vi.fn<() => Promise<void>>>;
        setClusterOptions: ReturnType<
          typeof vi.fn<(options: unknown) => Promise<void>>
        >;
        getClusterLeaves: (id: number) => Promise<MockFeature[]>;
        getClusterExpansionZoom: ReturnType<
          typeof vi.fn<() => Promise<number>>
        >;
      }
    >();
    sourceOptions = new globalThis.Map<string, Record<string, unknown>>();
    layers = new globalThis.Map<string, MockLayer>();
    images: string[] = [];
    canvasStyle = { cursor: "" };
    /** The radios in each group. */
    leaves: Record<number, MockFeature[]> = {};
    committedStyle: StyleSpecification | undefined;
    pendingStyle: StyleSpecification | string | undefined;
    transformStyle: TransformStyleFunction | undefined;
    fitBoundsCalls: Array<{
      bounds: [[number, number], [number, number]];
      options: Record<string, unknown>;
    }> = [];
    queryCalls: Array<{
      geometry: unknown;
      options: { layers?: string[] } | undefined;
    }> = [];
    queryHandler: (
      geometry: unknown,
      options?: { layers?: string[] },
    ) => MockFeature[] = () => [];
    handlers = new globalThis.Map<string, Set<(event: unknown) => void>>();
    keys = new globalThis.Map<string, (event: unknown) => void>();
    constructor(readonly options: { style?: string | StyleSpecification }) {
      MockMap.instances.push(this);
    }
    on(type: string, listener: (event: unknown) => void) {
      const listeners = this.handlers.get(type) ?? new Set();
      listeners.add(listener);
      this.handlers.set(type, listeners);
      return { unsubscribe: () => listeners.delete(listener) };
    }
    emit(type: string, event: unknown = {}) {
      if (type === "style.load") this.commitStyle();
      for (const listener of this.handlers.get(type) ?? []) listener(event);
    }
    addSource(id: string, options: Record<string, unknown> = {}) {
      this.sourceOptions.set(id, options);
      this.sources.set(id, {
        setData: vi.fn(
          () =>
            (id !== "coordinate-grid" && this.plans[this.generation]) ||
            Promise.resolve(),
        ),
        setClusterOptions: vi.fn(() => Promise.resolve()),
        getClusterLeaves: async (cluster) => this.leaves[cluster] ?? [],
        getClusterExpansionZoom: vi.fn(async () => 12),
      });
    }
    getSource(id: string) {
      return this.sources.get(id);
    }
    setStyle = vi.fn(
      (
        style: StyleSpecification | string,
        options: { transformStyle?: TransformStyleFunction; diff?: boolean },
      ) => {
        this.generation += 1;
        this.sources.clear();
        this.layers.clear();
        this.images = [];
        this.pendingStyle = style;
        this.transformStyle = options.transformStyle;
      },
    );
    commitStyle() {
      if (!this.pendingStyle) return;
      const style =
        typeof this.pendingStyle === "string" ? sampleStyle : this.pendingStyle;
      this.pendingStyle = undefined;
      this.committedStyle = this.transformStyle?.(undefined, style) ?? style;
      for (const [id, source] of Object.entries(this.committedStyle.sources))
        this.addSource(id, { ...source });
      for (const layer of this.committedStyle.layers) this.addLayer(layer);
    }
    getCanvas() {
      return {
        clientWidth: 1000,
        clientHeight: 600,
        style: this.canvasStyle,
        setAttribute() {},
        addEventListener: (type: string, listener: (event: unknown) => void) =>
          this.keys.set(type, listener),
        removeEventListener: (type: string) => this.keys.delete(type),
        getContext: () => this.context,
      };
    }
    getBounds() {
      return {
        getWest: () => 10,
        getEast: () => 12,
        getSouth: () => 44,
        getNorth: () => 46,
      };
    }
    center = { lng: 11, lat: 45 };
    getCenter() {
      return this.center;
    }
    getZoom() {
      return 8;
    }
    scale = 1;
    project(at: [number, number] | { lng: number; lat: number }) {
      const [longitude, latitude] = Array.isArray(at) ? at : [at.lng, at.lat];
      return {
        x:
          500 +
          (this.padding.left - this.padding.right) / 2 +
          (longitude - this.center.lng) * 100 * this.scale,
        y:
          300 +
          (this.padding.top - this.padding.bottom) / 2 -
          (latitude - this.center.lat) * 50 * this.scale,
      };
    }
    queryRenderedFeatures(geometry?: unknown, options?: { layers?: string[] }) {
      this.queryCalls.push({ geometry, options });
      return this.queryHandler(geometry, options);
    }
    addControl() {}
    addImage = vi.fn((id: string, _image: unknown) => {
      this.images.push(id);
    });
    updateImage = vi.fn((id: string, _image: unknown) => {
      if (!this.hasImage(id)) throw new Error(`Unknown image ${id}`);
    });
    hasImage(id: string) {
      return this.images.includes(id);
    }
    addLayer(layer: LayerSpecification) {
      this.layers.set(layer.id, layer);
    }
    setPaintProperty = vi.fn(
      (id: string, property: string, value: string | number) => {
        const layer = this.layers.get(id);
        if (!layer) throw new Error(`Unknown layer ${id}`);
        this.layers.set(id, {
          ...layer,
          paint: { ...layer.paint, [property]: value },
        });
      },
    );
    setLayoutProperty = vi.fn();
    missingImage: ((id: string) => void) | null = null;
    setMissingStyleImageResolver(resolver: MockMap["missingImage"]) {
      this.missingImage = resolver;
    }
    padding = { top: 0, right: 0, bottom: 0, left: 0 };
    getPadding() {
      return this.padding;
    }
    unproject([x, y]: [number, number]) {
      return {
        lng:
          this.center.lng +
          (x - 500 - (this.padding.left - this.padding.right) / 2) /
            (100 * this.scale),
        lat:
          this.center.lat -
          (y - 300 - (this.padding.top - this.padding.bottom) / 2) /
            (50 * this.scale),
      };
    }
    fitBounds(
      bounds: [[number, number], [number, number]],
      options: Record<string, unknown>,
    ) {
      this.fitBoundsCalls.push({ bounds, options });
      this.center = {
        lng: (bounds[0][0] + bounds[1][0]) / 2,
        lat: (bounds[0][1] + bounds[1][1]) / 2,
      };
    }
    jumpTo = vi.fn(
      (options: {
        center?: [number, number] | { lng: number; lat: number };
        padding?: MockMap["padding"];
        zoom?: number;
      }) => {
        if (options.center)
          this.center = Array.isArray(options.center)
            ? { lng: options.center[0], lat: options.center[1] }
            : options.center;
        if (options.padding) this.padding = options.padding;
      },
    );
    panBy = vi.fn();
    triggerRepaint() {}
    remove = vi.fn();
  }
  return { MockMap, MockMarker };
});

/** Every unit that the scale of the map had, in order. */
const scaleUnits = vi.hoisted((): string[] => []);
vi.mock("maplibre-gl", () => ({
  Map: mocks.MockMap,
  Marker: mocks.MockMarker,
  ScaleControl: class {
    constructor({ unit }: { unit: string }) {
      scaleUnits.push(unit);
    }
    setUnit = (unit: string) => scaleUnits.push(unit);
  },
}));
vi.mock("./map-bootstrap", () => ({}));
vi.mock("./colors", () => ({
  rendererColors: () => colors,
}));
vi.mock("./glyphs", () => ({
  nodeGlyph: (theme: RendererColors) => ({
    width: 64,
    height: 64,
    color: theme.backplate,
  }),
  clusterGlyph: (theme: RendererColors) => ({
    width: 84,
    height: 84,
    color: theme.cluster,
  }),
  clusterSize: () => 38,
}));

import { chooseUnits } from "../shared/unit-choice";
import { createMap } from "./map";

const dark: RendererColors = {
  canvas: "#121719",
  text: "#e7ece9",
  muted: "#a7b3ad",
  selected: "#72b6a8",
  backplate: "#0e1315",
  own: "#ffffff",
  look: "#edb954",
  mark: "#0e1315",
  ring: "#e7ece9",
  fresh: "#72b6a8",
  line: "#95cdbf",
  lineOpened: "#5fe6c4",
  lineOther: "#6aa0c6",
  lineTrace: "#fb8a35",
  lineLost: "#ff6b76",
  clusterBorder: "#72b6a8",
  clusterText: "#e7ece9",
  cluster: "#252d2e",
  outline: "#84938f",
  inferred: "#a7b3ad",
  stale: "#84938f",
  land: "#1c2426",
  green: "#202c2a",
  water: "#33434a",
  building: "#222b2d",
  road: "#3d4b4f",
  border: "#2f3b3e",
  place: "#a3b1ae",
  waterName: "#9fb6bd",
  labelHalo: "#1c2426",
};
const light: RendererColors = {
  ...dark,
  land: "#f0f4f2",
  waterName: "#34525e",
  labelHalo: "#f0f4f2",
  outline: "#6d7372",
  selected: "#237568",
  inferred: "#555e5a",
  backplate: "#ffffff",
  line: "#03483e",
  lineOpened: "#00685a",
  lineOther: "#0b2f9c",
  stale: "#6d7372",
  cluster: "#e4e9e7",
  text: "#202624",
};
const sampleStyle: StyleSpecification = {
  version: 8,
  sources: { tiles: { type: "vector", tiles: [] } },
  layers: [
    { id: "background", type: "background" },
    {
      id: "water-name",
      type: "symbol",
      source: "tiles",
      "source-layer": "water_name",
    },
    { id: "highway-shield-us", type: "symbol", source: "tiles" },
  ],
};
let colors = dark;

const disconnect = vi.fn();
class Context {
  isContextLost() {
    return false;
  }
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("WebGL2RenderingContext", Context);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect = disconnect;
    },
  );
  disconnect.mockClear();
  colors = dark;
  mocks.MockMap.instances = [];
  mocks.MockMarker.instances = [];
});
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function deferred() {
  let resolve!: () => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<void>((finish, fail) => {
    resolve = finish;
    reject = fail;
  });
  return { promise, resolve, reject };
}
async function settle() {
  for (let turn = 0; turn < 16; turn += 1) await Promise.resolve();
}
const scene: Scene = {
  nodes: [
    {
      id: "synthetic-a",
      name: "Synthetic A",
      protocol: "meshtastic",
      watched: false,
      freshness: "fresh",
      position: { longitude: 11, latitude: 45, freshness: "fresh" },
    },
    {
      id: "synthetic-b",
      name: "Synthetic B",
      protocol: "meshtastic",
      watched: false,
      freshness: "fresh",
      position: { longitude: 11.1, latitude: 45, freshness: "unknown" },
    },
  ],
  links: [
    {
      id: "synthetic-link",
      transmitter: "synthetic-a",
      receiver: "synthetic-b",
      evidence: "local_reception",
      snr_db: 0,
    },
  ],
  selected: "synthetic-a",
  showAllLinks: false,
};

function fixture(
  old: Promise<void>,
  replacement: Promise<void>,
  { load = true, online = true } = {},
) {
  const states: RenderState[] = [];
  const renderer = createMap(
    container,
    scene,
    { report: (state) => states.push(state), select() {}, choose() {} },
    online ? "https://style.example.invalid/style.json" : "",
    96,
  );
  const map = mocks.MockMap.instances[0];
  if (!map) throw new Error("Expected owned map instance");
  map.context = new Context();
  map.plans = [old, replacement];
  if (load) map.emit("style.load");
  return { renderer, map, states };
}

describe("style generation owns source updates", () => {
  it("renders the replacement style even when removed sources never settle", async () => {
    const { renderer, map, states } = fixture(
      new Promise(() => {}),
      Promise.resolve(),
    );
    try {
      expect(map.getSource("ht-nodes")?.setData).toHaveBeenCalledOnce();
      map.emit("error");
      map.emit("style.load");
      await settle();
      map.emit("render");
      map.emit("idle");
      expect(map.setStyle).toHaveBeenCalledWith(expect.any(Object), {
        diff: false,
      });
      expect(states.at(-1)).toMatchObject({
        phase: "ready",
        renderedRevision: 2,
        visibleNodeCount: 2,
        visibleLinkCount: 1,
      });
      expect(states.at(-1)?.message).toContain(BACKGROUND_FAILED);
    } finally {
      renderer.dispose();
    }
  });

  it("ignores a cluster picture that a replaced style still asks for", () => {
    const { renderer, map } = fixture(Promise.resolve(), Promise.resolve());
    const cluster = "ht-cluster-10";
    try {
      map.emit("error");
      map.missingImage?.(cluster);
      expect(map.images).not.toContain(cluster);
      map.emit("style.load");
      map.missingImage?.(cluster);
      expect(map.images).toContain(cluster);
      renderer.recolor();
      expect(map.updateImage).toHaveBeenCalledWith(cluster, expect.anything());
    } finally {
      renderer.dispose();
    }
  });

  it.each(["resolve", "reject"] as const)(
    "never lets an old %s clear the replacement generation's active update",
    async (completion) => {
      const old = deferred();
      const replacement = deferred();
      const { renderer, map, states } = fixture(
        old.promise,
        replacement.promise,
      );
      try {
        map.emit("error");
        map.emit("style.load");
        const source = map.getSource("ht-nodes");
        expect(source?.setData).toHaveBeenCalledOnce();
        if (completion === "resolve") old.resolve();
        else
          old.reject(
            new Error("The removed source rejected its pending update."),
          );
        await settle();
        renderer.update({ ...scene, showAllLinks: true });
        expect(source?.setData).toHaveBeenCalledOnce();
        map.emit("render");
        map.emit("idle");
        expect(states.at(-1)?.phase).toBe("loading");
        replacement.resolve();
        await settle();
        expect(source?.setData).toHaveBeenCalledTimes(2);
        map.emit("render");
        map.emit("idle");
        expect(states.at(-1)).toMatchObject({
          phase: "ready",
          renderedRevision: 3,
          visibleNodeCount: 2,
          visibleLinkCount: 1,
        });
      } finally {
        renderer.dispose();
      }
    },
  );
});

describe("map theme changes", () => {
  it("sets the external style with its first frame already colored", () => {
    const { renderer, map } = fixture(Promise.resolve(), Promise.resolve());
    try {
      expect(map.options.style).toBeUndefined();
      expect(map.setStyle).toHaveBeenCalledExactlyOnceWith(
        "https://style.example.invalid/style.json",
        { transformStyle: expect.any(Function) },
      );
      expect(map.committedStyle?.transition).toEqual({ duration: 0, delay: 0 });
      expect(map.committedStyle?.layers).toEqual([
        {
          id: "background",
          type: "background",
          paint: { "background-color": dark.land },
        },
        {
          id: "water-name",
          type: "symbol",
          source: "tiles",
          "source-layer": "water_name",
          paint: {
            "text-color": dark.waterName,
            "text-halo-color": dark.labelHalo,
            "text-halo-width": 1.2,
            "text-halo-blur": 0,
          },
        },
      ]);
      expect(map.setPaintProperty).not.toHaveBeenCalled();
    } finally {
      renderer.dispose();
    }
  });

  it("recolors the loaded map and all images without moving or requesting the scene again", async () => {
    const { renderer, map, states } = fixture(
      Promise.resolve(),
      Promise.resolve(),
    );
    try {
      const cluster = "ht-cluster-10";
      map.missingImage?.(cluster);
      expect(map.addImage).toHaveBeenCalledWith(
        cluster,
        { width: 84, height: 84, color: dark.cluster },
        { pixelRatio: 2 },
      );
      await settle();
      map.emit("render");
      map.emit("idle");
      const ready = states.at(-1);
      expect(ready).toMatchObject({ phase: "ready", renderedRevision: 1 });
      const frame = map.fitBoundsCalls.length;
      const jumps = map.jumpTo.mock.calls.length;
      const generation = map.generation;
      const reports = states.length;
      const source = map.getSource("ht-nodes");

      colors = light;
      renderer.recolor();
      map.emit("render");
      map.emit("idle");

      expect(map.setStyle).toHaveBeenCalledOnce();
      expect(map.generation).toBe(generation);
      expect(map.fitBoundsCalls).toHaveLength(frame);
      expect(map.jumpTo).toHaveBeenCalledTimes(jumps);
      expect(map.panBy).not.toHaveBeenCalled();
      expect(source?.setData).toHaveBeenCalledOnce();
      expect(states).toHaveLength(reports);
      expect(states.at(-1)).toBe(ready);
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "background",
        "background-color",
        light.land,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "water-name",
        "text-color",
        light.waterName,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-line-own",
        "line-color",
        light.line,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-line-opened",
        "line-color",
        light.lineOpened,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-line-other",
        "line-color",
        light.lineOther,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-edge-other",
        "line-color",
        light.backplate,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-precision-outline",
        "line-color",
        light.stale,
      );
      expect(map.setPaintProperty).toHaveBeenCalledWith(
        "ht-precision-fill",
        "fill-color",
        light.selected,
      );
      expect(map.updateImage.mock.calls.map(([id]) => id)).toEqual(map.images);
      expect(map.updateImage).toHaveBeenCalledWith(cluster, {
        width: 84,
        height: 84,
        color: light.cluster,
      });
      expect(map.updateImage).toHaveBeenCalledWith("meshtastic-fresh-false", {
        width: 64,
        height: 64,
        color: light.backplate,
      });
    } finally {
      renderer.dispose();
    }
  });

  it.each([true, false])(
    "applies the latest theme while loading a style with online basemap %s",
    async (online) => {
      const { renderer, map, states } = fixture(
        Promise.resolve(),
        Promise.resolve(),
        { load: false, online },
      );
      try {
        colors = light;
        renderer.recolor();
        expect(map.setStyle).toHaveBeenCalledOnce();
        expect(map.setPaintProperty).not.toHaveBeenCalled();
        expect(map.updateImage).not.toHaveBeenCalled();
        map.emit("style.load");
        map.missingImage?.("ht-cluster-10");
        await settle();
        map.emit("render");
        map.emit("idle");
        expect(map.layers.get(online ? "background" : "canvas")?.paint).toEqual(
          {
            "background-color": light.land,
          },
        );
        if (!online)
          expect(map.layers.get("coordinate-grid")?.paint).toMatchObject({
            "line-color": light.outline,
            "line-opacity": 0.48,
          });
        expect(map.addImage).toHaveBeenCalledWith(
          "ht-cluster-10",
          { width: 84, height: 84, color: light.cluster },
          { pixelRatio: 2 },
        );
        expect(map.setStyle).toHaveBeenCalledOnce();
        expect(states.at(-1)).toMatchObject({
          phase: "ready",
          renderedRevision: 1,
        });
      } finally {
        renderer.dispose();
      }
    },
  );

  it("keeps the ten-second basemap deadline when the theme changes", async () => {
    const { renderer, map, states } = fixture(
      Promise.resolve(),
      Promise.resolve(),
      { load: false },
    );
    try {
      vi.advanceTimersByTime(9_999);
      colors = light;
      renderer.recolor();
      expect(map.setStyle).toHaveBeenCalledOnce();
      vi.advanceTimersByTime(1);
      expect(map.setStyle).toHaveBeenCalledTimes(2);
      map.emit("style.load");
      await settle();
      map.emit("render");
      map.emit("idle");
      expect(map.layers.get("canvas")?.paint).toEqual({
        "background-color": light.land,
      });
      expect(states.at(-1)?.message).toContain(BACKGROUND_FAILED);
    } finally {
      renderer.dispose();
    }
  });
});

describe("the map owns its renderer, observer, and subscriptions", () => {
  it("releases each of them exactly once", async () => {
    const { renderer, map, states } = fixture(
      Promise.resolve(),
      Promise.resolve(),
    );
    await settle();
    renderer.dispose();
    renderer.dispose();
    expect(map.remove).toHaveBeenCalledOnce();
    expect(disconnect).toHaveBeenCalledOnce();
    expect(
      [...map.handlers].filter(([, listeners]) => listeners.size > 0),
    ).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
    const reported = states.length;
    map.emit("render");
    map.emit("idle");
    expect(states).toHaveLength(reported);
  });
});

describe("map interaction, framing, clusters, and labels", () => {
  it("groups at every zoom, keeps each marker on the map, and draws one picture for each state", async () => {
    const antimeridianScene: Scene = {
      nodes: [
        {
          id: "anti-west",
          name: "West 179",
          protocol: "meshtastic",
          watched: false,
          freshness: "fresh",
          position: { longitude: 179, latitude: 10, freshness: "unknown" },
        },
        {
          id: "anti-east",
          name: "East -179",
          protocol: "meshcore",
          watched: false,
          freshness: "fresh",
          position: { longitude: -179, latitude: 12, freshness: "stale" },
        },
      ],
      links: [],
      selected: null,
      showAllLinks: false,
    };
    const renderer = createMap(
      container,
      antimeridianScene,
      {
        report() {},
        select() {},
        choose() {},
      },
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      map.emit("style.load");
      await settle();
      expect(map.sourceOptions.get("ht-nodes")?.clusterMaxZoom).toBe(17);
      expect(map.fitBoundsCalls[0]?.bounds).toEqual([
        [179, 10],
        [181, 12],
      ]);
      expect(map.fitBoundsCalls[0]?.options.maxZoom).toBe(14);
      const clusterLayer = map.layers.get("ht-clusters") as
        | { layout?: Record<string, unknown> }
        | undefined;
      expect(map.sourceOptions.get("ht-nodes")?.clusterRadius).toBe(96);
      expect(clusterLayer?.layout?.["icon-allow-overlap"]).toBe(true);
      const fixedLayer = map.layers.get("ht-fixed-markers") as
        | { layout?: Record<string, unknown> }
        | undefined;
      expect(fixedLayer?.layout?.["icon-allow-overlap"]).toBe(true);
      expect(map.images.toSorted()).toEqual(
        ["meshcore", "meshtastic"].flatMap((protocol) =>
          ["fresh", "look", "old", "own"].flatMap((state) => [
            `${protocol}-${state}-false`,
            `${protocol}-${state}-true`,
          ]),
        ),
      );
    } finally {
      renderer.dispose();
    }
  });

  it("centers the selection of the first frame, and frames the nodes on a reset", async () => {
    const watched = { ...scene.nodes[1], id: "watched", watched: true };
    const nodes = [...scene.nodes, watched] as Scene["nodes"];
    const actions = { report() {}, select() {}, choose() {} };
    const renderer = createMap(container, { ...scene, nodes }, actions, "", 96);
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      map.emit("style.load");
      await settle();
      expect(map.fitBoundsCalls).toHaveLength(1);
      expect(map.jumpTo.mock.calls).toEqual([[{ center: [11, 45], zoom: 10 }]]);
      renderer.reset();
      expect(map.fitBoundsCalls).toHaveLength(2);
      expect(map.jumpTo).toHaveBeenCalledOnce();
    } finally {
      renderer.dispose();
    }
  });

  it("frames every own radio with a position, and nothing else", async () => {
    const at = (id: string, longitude: number, own: boolean) => ({
      ...scene.nodes[0],
      id,
      own,
      position: { ...scene.nodes[0]?.position, longitude, latitude: 45 },
    });
    const nodes = [
      at("home", 10, true),
      at("boat", 12, true),
      at("far", 40, false),
      { ...at("new", 0, true), position: null },
    ] as Scene["nodes"];
    const actions = { report() {}, select() {}, choose() {} };
    const renderer = createMap(
      container,
      { ...scene, nodes, selected: null },
      actions,
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      map.emit("style.load");
      await settle();
      renderer.frameOwn?.();
      const call = map.fitBoundsCalls.at(-1);
      expect(call?.bounds).toEqual([
        [10, 45],
        [12, 45],
      ]);
      expect(call?.options.maxZoom).toBe(12);
    } finally {
      renderer.dispose();
    }
  });

  it("keeps the picture still while a panel covers a part, and frames the nodes in the rest", async () => {
    const actions = { report() {}, select() {}, choose() {} };
    const renderer = createMap(
      container,
      { ...scene, selected: null },
      actions,
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      const beside = { top: 0, right: 0, bottom: 0, left: 400 };
      renderer.cover?.(beside);
      // Before the first frame there is no picture to keep.
      expect(map.jumpTo.mock.lastCall).toEqual([{ padding: beside }]);
      map.emit("style.load");
      await settle();

      const changed = { ...beside, left: 300 };
      const center = map.unproject([650, 300]);
      renderer.cover?.(changed);
      expect(map.jumpTo.mock.lastCall).toEqual([{ center, padding: changed }]);

      renderer.reset();
      expect(map.fitBoundsCalls.at(-1)?.options.padding).toBe(70);
      map.padding = { top: 0, right: 0, bottom: 440, left: 0 };
      renderer.reset();
      expect(map.fitBoundsCalls.at(-1)?.options.padding).toBe(40);
      map.padding = { top: 0, right: 0, bottom: 640, left: 0 };
      renderer.reset();
      expect(map.fitBoundsCalls.at(-1)?.options.padding).toBe(0);
    } finally {
      renderer.dispose();
    }
    map.jumpTo.mockClear();
    renderer.cover?.({ top: 0, right: 0, bottom: 0, left: 0 });
    expect(map.jumpTo).not.toHaveBeenCalled();
  });

  it("hits map edges within 8px tolerance when no marker or cluster is clicked", async () => {
    const select = vi.fn();
    const selectLink = vi.fn();
    const renderer = createMap(
      container,
      scene,
      {
        report() {},
        select,
        choose() {},
        selectLink,
      },
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      map.emit("style.load");
      await settle();
      map.queryHandler = (_geometry, options) => {
        if (options?.layers?.includes("ht-line-other"))
          return [
            {
              properties: { id: "synthetic-link", strength: "strong" },
              geometry: { type: "LineString", coordinates: [] },
            },
          ];
        return [];
      };
      map.emit("click", { point: { x: 100, y: 200 } });
      await settle();
      expect(selectLink).toHaveBeenCalledWith("synthetic-link");
      expect(select).not.toHaveBeenCalled();
      const edgeQuery = map.queryCalls.find((call) =>
        call.options?.layers?.includes("ht-line-other"),
      );
      expect(edgeQuery?.geometry).toEqual([
        [92, 192],
        [108, 208],
      ]);

      selectLink.mockClear();
      map.queryHandler = (_geometry, options) => {
        if (options?.layers?.includes("ht-fixed-markers"))
          return [
            {
              properties: { id: "synthetic-a" },
              geometry: { type: "Point", coordinates: [11, 45] },
            },
          ];
        return [
          {
            properties: { id: "synthetic-link", strength: "strong" },
            geometry: { type: "LineString", coordinates: [] },
          },
        ];
      };
      map.emit("click", { point: { x: 100, y: 200 } });
      await settle();
      expect(select).toHaveBeenCalledWith("synthetic-a");
      expect(selectLink).not.toHaveBeenCalled();

      vi.stubGlobal("matchMedia", (query: string) => ({
        matches: query === "(pointer: coarse)",
      }));
      select.mockClear();
      const fixed = {
        properties: { id: "synthetic-a" },
        geometry: { type: "Point" as const, coordinates: [11, 45] },
      };
      map.queryHandler = (_geometry, options) =>
        options?.layers?.includes("ht-clusters")
          ? [
              fixed,
              {
                properties: { cluster_id: 10 },
                geometry: { type: "Point", coordinates: [12, 45] },
              },
            ]
          : [fixed];
      map.leaves[10] = [
        {
          properties: { id: "synthetic-b" },
          geometry: { type: "Point", coordinates: [12, 45] },
        },
      ];
      map.emit("click", { point: { x: 100, y: 200 } });
      await settle();
      expect(select).toHaveBeenCalledWith("synthetic-a");
    } finally {
      renderer.dispose();
    }
  });

  it("renders bounded plain-text DOM marker labels for selected nodes and removes them on dispose", async () => {
    vi.stubGlobal("document", {
      createElement: () => {
        const node = {
          className: "",
          style: {} as Record<string, string>,
          dataset: {} as Record<string, string>,
          attributes: {} as Record<string, string>,
          children: [] as Array<{ textContent: string }>,
          textContent: "",
          setAttribute(name: string, value: string) {
            this.attributes[name] = value;
          },
          append(child: { textContent: string }) {
            this.children.push(child);
          },
        };
        return node;
      },
    });
    const untrustedScene: Scene = {
      ...scene,
      nodes: [
        {
          id: "synthetic-a",
          name: "<b>Unsafe & <img src=x></b>",
          protocol: "meshtastic",
          watched: true,
          freshness: "fresh",
          position: { longitude: 179, latitude: 10, freshness: "fresh" },
        },
        {
          id: "synthetic-b",
          name: "East -179",
          protocol: "meshtastic",
          watched: true,
          freshness: "fresh",
          position: { longitude: -179, latitude: 10, freshness: "fresh" },
        },
      ],
      selected: "synthetic-a",
    };
    const renderer = createMap(
      container,
      untrustedScene,
      {
        report() {},
        select() {},
        choose() {},
      },
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    try {
      map.emit("style.load");
      await settle();
      map.emit("render");
      map.emit("idle");
      expect(mocks.MockMarker.instances).toHaveLength(2);
      const selected = mocks.MockMarker.instances.find(
        (item) => item.element.dataset.nodeId === "synthetic-a",
      );
      const acrossDateline = mocks.MockMarker.instances.find(
        (item) => item.element.dataset.nodeId === "synthetic-b",
      );
      expect(selected?.added).toBe(true);
      expect(acrossDateline?.added).toBe(true);
      expect(selected?.element.style.pointerEvents).toBe("none");
      expect(selected?.element.dataset.selected).toBe("true");
      expect(selected?.element.children[0]?.textContent).toBe(
        "<b>Unsafe & <img src=x></b>",
      );
    } finally {
      renderer.dispose();
    }
    expect(mocks.MockMarker.instances.every((item) => item.removed)).toBe(true);
  });
});

describe("groups on the map", () => {
  const actions = { report() {}, select() {}, choose() {} };
  const point = (properties: Record<string, unknown>, longitude: number) => ({
    properties,
    geometry: { type: "Point", coordinates: [longitude, 45] },
  });

  async function open(
    current: Scene,
    callbacks: Partial<Parameters<typeof createMap>[2]> = {},
  ) {
    const renderer = createMap(
      container,
      current,
      { ...actions, ...callbacks },
      "",
      96,
    );
    const map = mocks.MockMap.instances[0];
    if (!map) throw new Error("Expected owned map instance");
    map.context = new Context();
    map.emit("style.load");
    await settle();
    return { renderer, map };
  }

  it("names the radio or the group under the pointer", async () => {
    vi.stubGlobal("document", {
      createElement: () => ({
        dataset: {},
        style: {},
        children: [] as unknown[],
        setAttribute() {},
        append(child: unknown) {
          this.children.push(child);
        },
      }),
    });
    const quiet = {
      ...scene,
      selected: null,
      nodes: scene.nodes.map((node) => ({ ...node, watched: false })),
    } as Scene;
    const { renderer, map } = await open(quiet);
    const name = () =>
      mocks.MockMarker.instances
        .filter(
          ({ element, added, removed }) =>
            element.className.includes("renderer-map-hover") &&
            added &&
            !removed,
        )
        .map(({ element }) => element.children[0]?.textContent);
    const over = async (...found: unknown[]) => {
      map.queryHandler = () => found as ReturnType<typeof map.queryHandler>;
      map.emit("mousemove", { point: { x: 10, y: 10 } });
      await settle();
    };
    try {
      const [first] = quiet.nodes;
      if (!first) throw new Error("The scene needs a radio");
      await over(point({ id: first.id }, 0));
      expect(map.canvasStyle.cursor).toBe("pointer");
      expect(name()).toEqual([first.name]);
      await over();
      expect(map.canvasStyle.cursor).toBe("");
      expect(name()).toEqual([]);
      map.emit("movestart");
      expect(name()).toEqual([]);
    } finally {
      renderer.dispose();
    }
    expect(map.handlers.get("mousemove")?.size ?? 0).toBe(0);
  });

  it("follows a fast slider with one change at a time and ends at the newest distance", async () => {
    const grouped = vi.fn();
    const { renderer, map } = await open(scene, { grouped });
    try {
      const nodes = map.getSource("ht-nodes");
      const first = deferred();
      nodes?.setClusterOptions.mockReturnValueOnce(first.promise);
      for (const pixels of [100, 120, 200]) renderer.group?.(pixels);
      const asked = () =>
        nodes?.setClusterOptions.mock.calls.map(
          ([options]) => (options as { clusterRadius: number }).clusterRadius,
        );
      expect(asked()).toEqual([100]);
      first.resolve();
      await settle();
      expect(asked()).toEqual([100, 200]);
      renderer.group?.(200);
      await settle();
      expect(asked()).toHaveLength(2);
      expect(grouped.mock.lastCall?.[0]).toMatchObject({ pixels: 200 });
    } finally {
      renderer.dispose();
    }
  });

  it("centers a selected marker in the revealed sheet area until the person pans", async () => {
    const initial = { ...scene, selected: null };
    const { renderer, map } = await open(initial, {
      select: (id) => renderer.update({ ...initial, selected: id }),
    });
    const sheet = (bottom: number) =>
      renderer.cover?.({ top: 0, right: 0, bottom, left: 0 });
    const place: [number, number] = [11, 45];
    try {
      map.queryHandler = (_geometry, options) =>
        options?.layers?.includes("ht-fixed-markers")
          ? [point({ id: "synthetic-a" }, 11)]
          : [];
      // Start with the menu minimized. Either order of scene and sheet updates works.
      map.emit("click", { point: { x: 410, y: 320 } });
      await settle();
      sheet(330);
      expect(map.project(place)).toEqual({ x: 500, y: 135 });
      sheet(520);
      expect(map.project(place)).toEqual({ x: 500, y: 40 });
      map.emit("movestart", { originalEvent: {} });
      map.center = { lng: 10.5, lat: 44.8 };
      const afterPan = map.project(place);
      sheet(250);
      expect(map.project(place).x).toBeCloseTo(afterPan.x);
      expect(map.project(place).y).toBeCloseTo(afterPan.y);
      map.jumpTo.mockClear();
      renderer.update({ ...scene, showAllLinks: true });
      await settle();
      expect(map.jumpTo).not.toHaveBeenCalled();
      map.emit("click", { point: afterPan });
      expect(map.project(place)).toEqual({ x: 500, y: 175 });
    } finally {
      renderer.dispose();
    }
  });

  it("uses the new node-list position and leaves a newer pan alone during a pending scene", async () => {
    const { renderer, map } = await open({ ...scene, selected: null });
    const next = {
      ...scene,
      nodes: scene.nodes.map((node) =>
        node.id === "synthetic-a"
          ? { ...node, position: { longitude: 13, latitude: 42 } }
          : node,
      ),
    };
    const held = deferred();
    try {
      renderer.cover?.({ top: 0, right: 0, bottom: 320, left: 0 });
      renderer.update(next);
      await settle();
      expect(map.project([13, 42])).toEqual({ x: 500, y: 140 });
      map.getSource("ht-nodes")?.setData.mockReturnValueOnce(held.promise);
      renderer.update({ ...next, selected: "synthetic-b" });
      renderer.pan(1, 0);
      map.jumpTo.mockClear();
      held.resolve();
      await settle();
      expect(map.jumpTo).not.toHaveBeenCalled();
    } finally {
      held.resolve();
      renderer.dispose();
    }
  });

  it.each(["pan", "regroup"])(
    "abandons pending group zooms after a %s",
    async (action) => {
      const { renderer, map } = await open(scene);
      const pending = deferred();
      const nodes = map.getSource("ht-nodes");
      if (!nodes) throw new Error("Missing clustered source");
      const leaves = vi.spyOn(nodes, "getClusterLeaves");
      nodes.getClusterExpansionZoom.mockReturnValueOnce(
        pending.promise.then(() => 12),
      );
      try {
        map.queryHandler = () => [
          point({ cluster_id: 7, point_count: 5 }, 11.2),
        ];
        map.emit("click", { point: { x: 450, y: 350 } });
        expect(nodes.getClusterExpansionZoom).toHaveBeenCalledOnce();
        expect(leaves).not.toHaveBeenCalled();
        if (action === "pan") map.emit("movestart", { originalEvent: {} });
        else renderer.group?.(50);
        map.jumpTo.mockClear();
        pending.resolve();
        await settle();
        expect(map.jumpTo).not.toHaveBeenCalled();
      } finally {
        pending.resolve();
        renderer.dispose();
      }
    },
  );

  it("keeps the map interactive when a tapped group left the worker index", async () => {
    const select = vi.fn();
    const { renderer, map } = await open(scene, { select });
    try {
      const nodes = map.getSource("ht-nodes");
      if (!nodes) throw new Error("Missing clustered source");
      nodes.getClusterExpansionZoom.mockRejectedValueOnce(
        new Error("Unknown cluster"),
      );
      map.queryHandler = () => [point({ cluster_id: 7, point_count: 2 }, 11.2)];
      map.emit("click", { point: { x: 450, y: 350 } });
      await settle();
      map.queryHandler = () => [point({ id: "synthetic-a" }, 11)];
      map.emit("click", { point: { x: 500, y: 300 } });
      expect(select).toHaveBeenCalledWith("synthetic-a");
    } finally {
      renderer.dispose();
    }
  });

  it("shares the visible group anchor with its lines during fractional zoom, regrouping, and pan", async () => {
    const { renderer, map } = await open(scene);
    const links = map.getSource("ht-links");
    if (!links) throw new Error("Missing line source");
    const lastData = () =>
      (links.setData.mock.lastCall as unknown as [FeatureCollection])[0];
    const anchor = (id: number) => {
      const features = lastData().features;
      const marker = features.find(
        (f) => f.properties?.cluster_id === id,
      )?.geometry;
      const line = features.find(
        (f) => f.properties?.id === "synthetic-link",
      )?.geometry;
      if (marker?.type !== "Point" || line?.type !== "LineString")
        throw new Error("Expected a drawn group and its joined line");
      const coords = marker.coordinates as [number, number];
      expect(map.project(line.coordinates.at(-1) as [number, number])).toEqual(
        map.project(coords),
      );
      return coords;
    };
    let group = point({ cluster_id: 7, point_count: 2 }, 11.1);
    map.queryHandler = (_geometry, options) =>
      options?.layers?.includes("ht-cluster-centers") ? [group] : [];
    map.leaves = {
      7: [point({ id: "synthetic-b" }, 11.1)],
      8: [point({ id: "synthetic-b" }, 12)],
    };
    const refresh = vi.fn();
    const stop = renderer.overlay?.follow(refresh);
    try {
      map.emit("render");
      map.emit("idle");
      await settle();
      const start = anchor(7);
      expect(start[0]).toBeGreaterThan(11.1);
      const query = map.queryHandler;
      map.queryHandler = (geometry, options) =>
        options?.layers?.includes("ht-clusters")
          ? [point({ cluster_id: 7, point_count: 2 }, start[0])]
          : query(geometry, options);
      map.emit("click", { point: map.project(start) });
      await settle();
      expect(map.jumpTo).toHaveBeenLastCalledWith({
        center: [11.1, 45],
        zoom: 12,
      });
      map.queryHandler = query;
      expect(map.layers.get("ht-clusters")).toMatchObject({
        source: "ht-links",
      });
      const writes = links.setData.mock.calls.length;
      map.emit("movestart", { originalEvent: {} });
      map.scale = Math.SQRT2;
      map.emit("move");
      map.emit("render");
      await settle();
      expect(anchor(7)).toEqual(start);
      expect(links.setData).toHaveBeenCalledTimes(writes);
      // The packet canvas keeps the displayed anchor while the new tiles are pending.
      const tileUpdate = deferred();
      links.setData.mockReturnValueOnce(tileUpdate.promise);
      // Worker tiles now show a different group before this gesture comes to rest.
      group = point({ cluster_id: 8, point_count: 3 }, 12);
      map.emit("render");
      await settle();
      const ids = new Set(["synthetic-b"]);
      expect((await renderer.overlay?.places(ids))?.get("synthetic-b")).toEqual(
        {
          longitude: start[0],
          latitude: start[1],
        },
      );
      tileUpdate.resolve();
      await settle();
      expect(anchor(8)).not.toEqual(start);
      expect((await renderer.overlay?.places(ids))?.get("synthetic-b")).toEqual(
        {
          longitude: 12,
          latitude: 45,
        },
      );
      expect(refresh.mock.lastCall).toEqual([true]);
      const changed = links.setData.mock.calls.length;
      map.center = { lng: 12.5, lat: 45 };
      map.emit("move");
      map.emit("render");
      await settle();
      expect(anchor(8)).toEqual([12, 45]);
      expect(links.setData).toHaveBeenCalledTimes(changed);
    } finally {
      stop?.();
      renderer.dispose();
    }
  });

  it("moves a group away from the selected radio and ends its lines at the group", async () => {
    const { renderer, map } = await open(scene);
    try {
      map.leaves = { 7: [point({ id: "synthetic-b" }, 11.1)] };
      map.queryHandler = (_geometry, options) =>
        options?.layers?.includes("ht-cluster-centers")
          ? [point({ cluster_id: 7, point_count: 4 }, 11.1)]
          : [];
      map.emit("render");
      map.emit("idle");
      await settle();
      const [data] = (map.getSource("ht-links")?.setData.mock.lastCall ??
        []) as unknown as [
        { features: { geometry: { coordinates: number[][] } }[] },
      ];
      const end = data.features[0]?.geometry.coordinates[1]?.[0] ?? 0;
      // Beside the group's middle, because the group moved to the right.
      expect(end).toBeGreaterThan(11.1);
    } finally {
      renderer.dispose();
    }
  });

  it("moves the lines when a group keeps its ID but gets other radios", async () => {
    const { renderer, map } = await open(scene);
    try {
      let group = point({ cluster_id: 7, point_count: 2 }, 12);
      map.leaves = { 7: [point({ id: "synthetic-b" }, 12)] };
      map.queryHandler = (_geometry, options) =>
        options?.layers?.includes("ht-cluster-centers") ? [group] : [];
      const end = async () => {
        map.emit("render");
        map.emit("idle");
        await settle();
        const [data] = (map.getSource("ht-links")?.setData.mock.lastCall ??
          []) as unknown as [
          { features: { geometry: { coordinates: number[][] } }[] },
        ];
        return data.features[0]?.geometry.coordinates[1]?.[0] ?? 0;
      };
      const before = await end();
      group = point({ cluster_id: 7, point_count: 3 }, 13);
      expect(await end()).toBeGreaterThan(before);
    } finally {
      renderer.dispose();
    }
  });

  it.each(["scene", "grouping"] as const)(
    "discards old cluster lookups after a change to the %s",
    async (change) => {
      const { renderer, map } = await open(scene);
      const nodes = map.getSource("ht-nodes");
      const links = map.getSource("ht-links");
      if (!nodes || !links) throw new Error("Expected map sources");
      const oldLeaves = deferred();
      const pendingScene = deferred();
      const lookup = vi
        .spyOn(nodes, "getClusterLeaves")
        .mockReturnValueOnce(
          oldLeaves.promise.then(() => [point({ id: "synthetic-b" }, 12)]),
        );
      try {
        map.queryHandler = (_geometry, options) =>
          options?.layers?.includes("ht-cluster-centers")
            ? [point({ cluster_id: 7, point_count: 2 }, 12)]
            : [];
        map.emit("render");
        map.emit("idle");
        expect(lookup).toHaveBeenCalledWith(7, expect.any(Number), 0);
        if (change === "scene") {
          nodes.setData.mockReturnValueOnce(pendingScene.promise);
          renderer.update({
            ...scene,
            trafficVisibility: { radio: false, mqtt: false },
          });
        } else {
          renderer.group?.(48);
        }
        const writes = links.setData.mock.calls.length;
        oldLeaves.resolve();
        await settle();
        expect(links.setData.mock.calls).toHaveLength(writes);
      } finally {
        pendingScene.resolve();
        renderer.dispose();
      }
    },
  );

  it("tells a layer above it where radios are drawn, also inside a group", async () => {
    const { renderer, map } = await open(scene);
    try {
      const overlay = renderer.overlay;
      if (!overlay) throw new Error("Expected access for a layer");
      const ids = new Set(["synthetic-a", "synthetic-b", "unknown"]);
      const own = await overlay.places(ids);
      expect([...own.keys()].sort()).toEqual(["synthetic-a", "synthetic-b"]);
      map.leaves = {
        7: [point({ id: "synthetic-a" }, 12), point({ id: "synthetic-b" }, 12)],
      };
      map.queryHandler = (_geometry, options) =>
        options?.layers?.includes("ht-cluster-centers")
          ? [point({ cluster_id: 7, point_count: 2 }, 12)]
          : [];
      const follower = vi.fn();
      const stop = overlay.follow(follower);
      map.emit("render");
      map.emit("idle");
      await settle();
      expect(follower.mock.calls).toEqual([[true], [true]]);
      const grouped = await overlay.places(ids);
      expect(grouped.get("synthetic-a")).toEqual(grouped.get("synthetic-b"));
      expect(grouped.get("synthetic-a")).not.toEqual(own.get("synthetic-a"));
      stop();
      map.emit("move");
      expect(follower).toHaveBeenCalledTimes(2);
    } finally {
      renderer.dispose();
    }
  });

  type Line = { strength: string; traced?: boolean; selected?: boolean };
  /** What a layer gives one line, as the library evaluates it. */
  function lineValue(
    map: InstanceType<typeof mocks.MockMap>,
    layer: string,
    property: string,
    zoom: number,
    { traced = false, selected = false, ...line }: Line & object,
  ): unknown {
    const { paint, layout } = map.layers.get(layer) ?? {};
    const value = Object.assign({}, layout, paint) as Record<string, unknown>;
    const types = Object.assign(
      {},
      latest.paint_line,
      latest.layout_line,
    ) as unknown as Record<string, StylePropertySpecification>;
    const parsed = createExpression(value[property], property, types[property]);
    if (parsed.result === "error")
      throw new Error(JSON.stringify(parsed.value));
    return parsed.value.evaluateWithoutErrorHandling(
      { zoom },
      { type: 2, properties: { traced, selected, ...line } },
    );
  }

  it("draws the lines of each owner above their own casing, own lines last", async () => {
    const { renderer, map } = await open(scene);
    try {
      expect(
        [...map.layers.keys()].filter((id) => /^ht-(edge|line)-/.test(id)),
      ).toEqual([
        "ht-edge-other",
        "ht-line-other",
        "ht-edge-opened",
        "ht-line-opened",
        "ht-edge-own",
        "ht-line-own",
      ]);
      for (const [owner, color] of [
        ["own", dark.line],
        ["opened", dark.lineOpened],
        ["other", dark.lineOther],
      ] as const) {
        const only = {
          filter: ["==", ["get", "owner"], owner],
          layout: { "line-cap": "round" },
        };
        expect(map.layers.get(`ht-edge-${owner}`)).toMatchObject({
          ...only,
          paint: { "line-color": dark.backplate },
        });
        expect(map.layers.get(`ht-edge-${owner}`)?.paint).not.toHaveProperty(
          "line-dasharray",
        );
        expect(map.layers.get(`ht-line-${owner}`)).toMatchObject({
          ...only,
          paint: { "line-color": color },
        });
        const order = (line: Line) =>
          Number(lineValue(map, `ht-line-${owner}`, "line-sort-key", 11, line));
        const open = order({ strength: "mqtt", selected: true });
        expect(open).toBeGreaterThan(order({ strength: "strong" }));
        expect(order({ strength: "strong" })).toBeGreaterThan(
          order({ strength: "faint" }),
        );
        expect(order({ strength: "faint" })).toBeGreaterThan(
          order({ strength: "mqtt" }),
        );
      }
      expect(map.layers.get("ht-precision-outline")).toMatchObject({
        paint: { "line-color": dark.stale },
      });
    } finally {
      renderer.dispose();
    }
  });

  it("keeps one length of dash on the screen at every width", async () => {
    const { renderer, map } = await open(scene);
    try {
      const lines = ["faint", "unknown", "good", "strong"].flatMap((strength) =>
        [false, true].flatMap((selected) =>
          [false, true].map((traced) => ({ strength, selected, traced })),
        ),
      );
      for (const zoom of [8, 9, 10, 11, 16])
        for (const line of lines) {
          const value = (layer: string, property: string) =>
            lineValue(map, layer, property, zoom, line);
          const seen = (owner: string) => {
            const width = Number(value(`ht-line-${owner}`, "line-width"));
            const [dash = 0, gap = 0] = value(
              `ht-line-${owner}`,
              "line-dasharray",
            ) as number[];
            // The library drops what is left of a whole number.
            expect(Number.isInteger(dash + gap)).toBe(true);
            expect(gap).toBeGreaterThan(1);
            return {
              painted: (dash + 1) * width,
              period: (dash + gap) * width,
              tolerance: line.selected || line.traced ? 0.37 : 0.09,
            };
          };
          const other = seen("other");
          const opened = seen("opened");
          expect(Math.abs(other.period / 16 - 1)).toBeLessThan(other.tolerance);
          expect(Math.abs(opened.period / 27 - 1)).toBeLessThan(
            opened.tolerance,
          );
          // Whatever the widths, no line of another radio looks like an opened one.
          expect(other.painted).toBeLessThan(14);
          expect(opened.painted).toBeGreaterThan(16);
          expect(value("ht-line-own", "line-dasharray")).toEqual([1_000]);
        }
    } finally {
      renderer.dispose();
    }
  });

  it("draws round dots over MQTT, and keeps them large enough for their color", async () => {
    const { renderer, map } = await open(scene);
    try {
      const value = (layer: string, zoom: number, traced = true) =>
        lineValue(map, layer, "line-width", zoom, { strength: "mqtt", traced });
      for (const owner of ["own", "opened", "other"]) {
        const layer = `ht-line-${owner}`;
        for (const zoom of [8, 10, 12])
          expect(
            lineValue(map, layer, "line-dasharray", zoom, { strength: "mqtt" }),
          ).toEqual([0, 2]);
        expect(value(layer, 11)).toBeCloseTo(3.8);
        expect(value(layer, 10.15)).toBeCloseTo(2.85);
        expect(value(layer, 9)).toBeCloseTo(2.47);
        // The casing shrinks by the same factor.
        expect(value(`ht-edge-${owner}`, 11)).toBeCloseTo(7.8);
        expect(value(`ht-edge-${owner}`, 9)).toBeCloseTo(5.07);
      }
    } finally {
      renderer.dispose();
    }
  });

  it("widens a saved hop by radio at wide zooms, and the open line at every zoom", async () => {
    const { renderer, map } = await open(scene);
    try {
      const value = (layer: string, zoom: number, line: Line) =>
        lineValue(map, layer, "line-width", zoom, line);
      const hop = { strength: "good", traced: true };
      expect(value("ht-line-other", 9, hop)).toBeCloseTo(7.2);
      expect(value("ht-edge-other", 9, hop)).toBeCloseTo(11.2);
      expect(value("ht-line-other", 11, hop)).toBeCloseTo(3.75);
      const open = { strength: "faint", selected: true };
      expect(value("ht-line-own", 9, open)).toBe(5);
      expect(value("ht-line-own", 9, { strength: "faint" })).toBe(2.5);
    } finally {
      renderer.dispose();
    }
  });

  it("lets the lines by radio step back, but neither the casing nor the dots over MQTT", async () => {
    const { renderer, map } = await open(scene);
    const layers = ["ht-line-other", "ht-line-opened", "ht-line-own"];
    const opacity = (line: Line) =>
      layers.map((id) => lineValue(map, id, "line-opacity", 11, line));
    const edges = () =>
      ["other", "opened", "own"].map((owner) =>
        Object.hasOwn(
          map.layers.get(`ht-edge-${owner}`)?.paint ?? {},
          "line-opacity",
        ),
      );
    const stepsBack = () => {
      expect(opacity({ strength: "good" })).toEqual([0.82, 0.82, 0.82]);
      expect(opacity({ strength: "good", selected: true })).toEqual([1, 1, 1]);
      expect(opacity({ strength: "mqtt" })).toEqual([1, 1, 1]);
      expect(edges()).toEqual([false, false, false]);
    };
    try {
      renderer.overlay?.calm(true);
      stepsBack();
      map.layers.clear();
      map.emit("style.load");
      stepsBack();
      renderer.overlay?.calm(false);
      for (const id of layers)
        expect(map.layers.get(id)?.paint).toMatchObject({ "line-opacity": 1 });
    } finally {
      renderer.dispose();
    }
  });

  it("fades an unselected line by radio between half and all of its freshness window", async () => {
    const { renderer, map } = await open({
      ...scene,
      linkReferenceTime: Date.parse("2026-12-29T01:30:00Z"),
    });
    try {
      const opacity = (line: object) =>
        lineValue(map, "ht-line-own", "line-opacity", 10, {
          strength: "good",
          ...line,
        });
      expect(opacity({ fadeAfter: 0, fadeSeconds: 3600 })).toBe(1);
      expect(opacity({ fadeAfter: -1800, fadeSeconds: 3600 })).toBeCloseTo(
        0.86,
      );
      expect(opacity({ fadeAfter: -3600, fadeSeconds: 3600 })).toBe(0.72);
      const old = { fadeAfter: -7200, fadeSeconds: 3600 };
      expect(opacity(old)).toBe(0.72);
      expect(opacity({ ...old, selected: true })).toBe(1);
      expect(opacity({})).toBe(1);
      expect(opacity({ ...old, strength: "mqtt" })).toBe(1);
      renderer.overlay?.calm(true);
      expect(opacity({ fadeAfter: 0, fadeSeconds: 3600 })).toBe(0.82);
      expect(opacity({ ...old, strength: "mqtt" })).toBe(1);
    } finally {
      renderer.dispose();
    }
  });

  it("centers the open radio again when one of its lines closes", async () => {
    const opened = { ...scene, selected: "synthetic-a", selectedLink: null };
    const { renderer, map } = await open(opened);
    try {
      renderer.update({ ...opened, selectedLink: "synthetic-link" });
      await settle();
      map.jumpTo.mockClear();
      renderer.update({ ...opened });
      await settle();
      expect(map.jumpTo).toHaveBeenCalledWith(
        expect.objectContaining({ center: [11, 45] }),
      );
      map.jumpTo.mockClear();
      renderer.update({ ...opened, links: [...opened.links] });
      await settle();
      expect(map.jumpTo).not.toHaveBeenCalled();
    } finally {
      renderer.dispose();
    }
  });

  it("moves for a route only when a part of it is out of sight", async () => {
    const { renderer, map } = await open(scene);
    const fit = vi.spyOn(map, "fitBounds");
    const ids = new Set(["synthetic-a", "synthetic-b"]);
    try {
      renderer.overlay?.reveal(ids);
      expect(fit).not.toHaveBeenCalled();
      map.center = { lng: map.center.lng + 20, lat: map.center.lat };
      renderer.overlay?.reveal(ids);
      expect(fit).toHaveBeenCalledOnce();
    } finally {
      renderer.dispose();
    }
  });

  it("frames the first radio with a position, also after an empty start", async () => {
    const { renderer, map } = await open({ ...scene, nodes: [], links: [] });
    const fit = vi.spyOn(map, "fitBounds");
    const jump = map.jumpTo.mockClear();
    try {
      renderer.update({ ...scene, nodes: [], links: [], selected: null });
      await settle();
      // More empty results leave the map where the person moved it.
      expect(jump).not.toHaveBeenCalled();
      renderer.update(scene);
      await settle();
      expect(fit).toHaveBeenCalledOnce();
      renderer.update({ ...scene });
      await settle();
      expect(fit).toHaveBeenCalledOnce();
    } finally {
      renderer.dispose();
    }
  });

  it("frames a small mesh again while it grows, until the person moves the map", async () => {
    const first = scene.nodes.find((node) => node.position);
    if (!first) throw new Error("no place");
    const near = (index: number) => ({
      ...first,
      id: `near-${index}`,
      position: { longitude: index, latitude: 1 },
    });
    const small = { ...scene, links: [], selected: null, nodes: [first] };
    const { renderer, map } = await open(small);
    const fit = vi.spyOn(map, "fitBounds");
    try {
      renderer.update({ ...small, nodes: [first, near(1)] });
      await settle();
      expect(fit).toHaveBeenCalledOnce();
      renderer.zoom(1);
      renderer.update({ ...small, nodes: [first, near(1), near(2)] });
      await settle();
      expect(fit).toHaveBeenCalledOnce();
    } finally {
      renderer.dispose();
    }
  });

  it("changes the unit of its scale with the choice of the person", () => {
    chooseUnits("imperial");
    scaleUnits.length = 0;
    const { renderer } = fixture(Promise.resolve(), Promise.resolve());
    chooseUnits("metric");
    chooseUnits("imperial");
    expect(scaleUnits).toEqual(["imperial", "metric", "imperial"]);
    renderer.dispose();
    chooseUnits("device");
    expect(scaleUnits).toHaveLength(3);
  });

  it("offers the choices for the middle of the map on Enter, and on no other key", async () => {
    const opened = vi.fn();
    const { renderer, map } = await open(scene, { open: opened });
    const press = (key: string) => {
      const preventDefault = vi.fn();
      map.keys.get("keydown")?.({ key, preventDefault });
      return preventDefault;
    };
    expect(press("a")).not.toHaveBeenCalled();
    expect(opened).not.toHaveBeenCalled();
    expect(press("Enter")).toHaveBeenCalledOnce();
    expect(opened).toHaveBeenCalledWith({ x: 500, y: 300 });
    renderer.dispose();
    expect(map.keys.size).toBe(0);
  });
});
