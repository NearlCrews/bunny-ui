import type { MultiDirectedGraph } from "graphology";
import type { SigmaOptions } from "sigma/types";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RenderState, Scene } from "./contracts";
import type { LayoutRequest, LayoutResponse } from "./layout";

const mocks = vi.hoisted(() => {
  class MockCamera {
    state = { x: 0.5, y: 0.5, ratio: 1, angle: 0 };
    listeners = new Set<() => void>();
    getState() {
      return this.state;
    }
    setState(next: Partial<MockCamera["state"]>) {
      this.state = { ...this.state, ...next };
      for (const listener of this.listeners) listener();
    }
    on(_type: string, listener: () => void) {
      this.listeners.add(listener);
    }
    off(_type: string, listener: () => void) {
      this.listeners.delete(listener);
    }
  }
  class MockSigma {
    static instances: MockSigma[] = [];
    listeners = new Map<string, Set<(event: unknown) => void>>();
    styles: SigmaOptions["styles"];
    camera = new MockCamera();
    setCustomBBox = vi.fn();
    kill = vi.fn();
    scheduleRefresh = vi.fn();
    resize = vi.fn();
    setStyles = vi.fn((styles: SigmaOptions["styles"]) => {
      this.styles = styles;
      this.render();
    });
    constructor(
      readonly graph: MultiDirectedGraph,
      _container: HTMLElement,
      options: SigmaOptions,
    ) {
      this.styles = options.styles;
      MockSigma.instances.push(this);
    }
    getCamera() {
      return this.camera;
    }
    getDimensions() {
      return { width: 800, height: 600 };
    }
    getEdgeDisplayData() {
      return { visibility: "visible" };
    }
    getWebGLContext() {
      return new Context();
    }
    render() {
      for (const listener of this.listeners.get("afterRender") ?? [])
        listener(undefined);
    }
    on(type: string, listener: (event: unknown) => void) {
      const listeners = this.listeners.get(type) ?? new Set();
      this.listeners.set(type, listeners.add(listener));
    }
    off(type: string, listener: (event: unknown) => void) {
      this.listeners.get(type)?.delete(listener);
    }
  }
  class MockWorker {
    static instances: MockWorker[] = [];
    static refused = false;
    onmessage: ((event: { data: LayoutResponse }) => void) | null = null;
    onerror: (() => void) | null = null;
    requests: LayoutRequest[] = [];
    terminate = vi.fn();
    constructor() {
      if (MockWorker.refused) throw new Error("The worker was refused.");
      MockWorker.instances.push(this);
    }
    postMessage(request: LayoutRequest) {
      this.requests.push(request);
    }
  }
  class MockObserver {
    static instances: MockObserver[] = [];
    observe = vi.fn();
    disconnect = vi.fn();
    constructor() {
      MockObserver.instances.push(this);
    }
  }
  return { MockSigma, MockWorker, MockObserver };
});

vi.mock("sigma", () => ({ default: mocks.MockSigma }));
vi.mock("sigma/rendering", () => ({
  extremityArrow: () => ({}),
  pathCurved: () => ({}),
  pathLine: () => ({}),
  sdfCircle: () => ({}),
  sdfDiamond: () => ({}),
}));
vi.mock("./topology-primitives", () => ({
  evidenceLayer: () => ({}),
  hollowArrow: () => ({}),
  markerLayer: () => ({}),
}));
vi.mock("./colors", () => ({ rendererColors: () => colors }));

import { createTopology } from "./topology";

class Context {
  isContextLost() {
    return false;
  }
}
const dark = {
  canvas: "#121719",
  line: "own line",
  lineOpened: "opened line",
  lineOther: "other line",
  inferred: "guess",
  text: "#e7ece9",
  stale: "#84938f",
};
const light = {
  ...dark,
  canvas: "#ffffff",
  text: "#202624",
  stale: "#6d7372",
};
let colors = dark;

const anchor = {
  id: "synthetic-anchor",
  name: "Synthetic Anchor",
  protocol: "meshtastic",
  watched: false,
  position: null,
} satisfies Scene["nodes"][number];
const scene: Scene = {
  nodes: [
    {
      id: "synthetic-a",
      name: "Synthetic A",
      protocol: "meshtastic",
      watched: false,
      freshness: "fresh",
      position: null,
    },
    anchor,
  ],
  links: [
    {
      id: "synthetic-link",
      transmitter: "synthetic-a",
      receiver: anchor.id,
      evidence: "local_reception",
      snr_db: null,
    },
  ],
  selected: null,
  showAllLinks: null,
};

beforeEach(() => {
  colors = dark;
  vi.useFakeTimers();
  vi.stubGlobal("WebGL2RenderingContext", Context);
  vi.stubGlobal("document", {
    createElement: () => ({ getContext: () => null }),
  });
  vi.stubGlobal("Worker", mocks.MockWorker);
  vi.stubGlobal("getComputedStyle", () => ({ fontFamily: "sans-serif" }));
  vi.stubGlobal("ResizeObserver", mocks.MockObserver);
  mocks.MockSigma.instances = [];
  mocks.MockWorker.instances = [];
  mocks.MockWorker.refused = false;
  mocks.MockObserver.instances = [];
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function fixture() {
  const states: RenderState[] = [];
  const renderer = createTopology({} as HTMLDivElement, scene, {
    report: (state) => states.push(state),
    select() {},
    choose() {},
  });
  const [sigma] = mocks.MockSigma.instances;
  const [worker] = mocks.MockWorker.instances;
  const [observer] = mocks.MockObserver.instances;
  if (!sigma || !worker || !observer)
    throw new Error("Expected the resources of one topology");
  return { renderer, states, sigma, worker, observer };
}

describe("topology theme changes", () => {
  it("refreshes styles with the existing positions and acknowledges no new revision", () => {
    const { renderer, states, sigma, worker } = fixture();
    try {
      worker.onmessage?.({
        data: {
          revision: 1,
          positions: [
            ["synthetic-a", { x: 0.25, y: 0.5, protocol: "meshtastic" }],
            [anchor.id, { x: 0.75, y: 0.5, protocol: "meshtastic" }],
          ],
        },
      });
      sigma.render();
      expect(states.at(-1)).toMatchObject({
        phase: "ready",
        renderedRevision: 1,
      });
      const reports = states.length;
      expect(sigma.graph.size).toBe(1);
      const node = sigma.graph.getNodeAttributes("synthetic-a");
      expect(node).toMatchObject({
        label: "Synthetic A",
        nameSide: expect.any(String),
      });
      colors = light;
      renderer.recolor();

      expect(sigma.setStyles).toHaveBeenCalledOnce();
      expect(sigma.styles).toMatchObject({
        stage: { background: light.canvas },
        nodes: { labelColor: light.text },
      });
      expect(sigma.graph.getNodeAttributes("synthetic-a")).toBe(node);
      expect(node).toMatchObject({ x: 0.25, y: 0.5 });
      expect(worker.requests).toHaveLength(1);
      expect(states).toHaveLength(reports);
    } finally {
      renderer.dispose();
    }
  });

  it("applies the chosen styles when the pending layout arrives", () => {
    const { renderer, states, sigma, worker } = fixture();
    try {
      renderer.update({
        ...scene,
        nodes: [
          {
            id: "synthetic-b",
            name: "Synthetic B",
            protocol: "meshtastic",
            watched: true,
            freshness: "stale",
            position: null,
          },
          anchor,
        ],
        links: scene.links.map((link) => ({
          ...link,
          transmitter: "synthetic-b",
        })),
      });
      colors = light;
      renderer.recolor();
      expect(worker.requests.map(({ revision }) => revision)).toEqual([1, 2]);
      expect(sigma.graph.order).toBe(0);
      expect(states.at(-1)?.phase).toBe("loading");
      worker.onmessage?.({
        data: {
          revision: 1,
          positions: [["synthetic-a", { x: 0, y: 0, protocol: "meshtastic" }]],
        },
      });
      expect(sigma.graph.order).toBe(0);
      worker.onmessage?.({
        data: {
          revision: 2,
          positions: [
            ["synthetic-b", { x: 0.4, y: 0.6, protocol: "meshtastic" }],
            [anchor.id, { x: 0.75, y: 0.5, protocol: "meshtastic" }],
          ],
        },
      });
      sigma.render();

      expect(states.at(-1)).toMatchObject({
        phase: "ready",
        renderedRevision: 2,
      });
      const node = sigma.graph.getNodeAttributes("synthetic-b");
      expect(node).toMatchObject({ x: 0.4, y: 0.6, freshness: "stale" });
      const style = sigma.styles?.nodes as
        | {
            color: (attributes: typeof node) => string;
          }
        | undefined;
      expect(style?.color(node)).toBe(light.stale);
      expect(worker.requests).toHaveLength(2);
    } finally {
      renderer.dispose();
    }
  });
});

describe("lines in the topology", () => {
  it.each([
    [3, 2.5, 2, 1.5],
    [101, 2, 1.5, 1],
  ])(
    "shows with %i lines whose they are, and marks only the selected one",
    (count, own, opened, others) => {
      const { renderer, sigma, worker } = fixture();
      const radios = ["own", "opened", "third", "fourth"];
      const link = (
        id: string,
        from: string,
        to: string,
        evidence: string,
      ) => ({
        id,
        transmitter: from,
        receiver: to,
        evidence,
        snr_db: null,
      });
      try {
        renderer.update({
          ...scene,
          selected: "opened",
          selectedLink: "chosen",
          showAllLinks: true,
          nodes: radios.map((id) => ({ ...anchor, id, own: id === "own" })),
          links: [
            link("mine", "opened", "own", "local_reception"),
            link("chosen", "opened", "third", "local_reception"),
            link("guess", "own", "third", "inferred"),
            ...Array.from({ length: count - 3 }, (_, index) =>
              link(`extra-${index}`, "own", "fourth", "local_reception"),
            ),
            link("far", "third", "fourth", "neighbor_info"),
            link("open", "fourth", "opened", "neighbor_info"),
          ].slice(count === 3 ? 0 : 2),
        });
        worker.onmessage?.({
          data: {
            revision: 2,
            positions: radios.map((id, x) => [
              id,
              { x, y: 0, protocol: "meshtastic" },
            ]),
          },
        });
        const style = sigma.styles?.edges as unknown as {
          color: (attributes: object) => string;
          size: (attributes: object) => number;
        };
        const look = (id: string) => {
          const attributes = sigma.graph.getEdgeAttributes(id);
          return [style.color(attributes), style.size(attributes)];
        };
        expect(look("far")).toEqual(["other line", others]);
        expect(look("open")).toEqual(["opened line", opened]);
        expect(look("guess")[0]).toBe("guess");
        if (count === 3) {
          expect(look("mine")).toEqual(["own line", own]);
          expect(look("chosen")).toEqual(["opened line", 3]);
        } else expect(look("extra-0")).toEqual(["own line", own]);
      } finally {
        renderer.dispose();
      }
    },
  );
});

describe("names in the topology", () => {
  it("gives a name its room when the view comes nearer, and takes it back", () => {
    const { renderer, sigma, worker } = fixture();
    try {
      // A third radio far away makes the first two stand near each other.
      renderer.update({
        ...scene,
        nodes: [
          ...scene.nodes,
          { ...anchor, id: "synthetic-far", name: "Synthetic Far" },
        ],
        links: [
          ...scene.links,
          ...scene.links.map((link) => ({
            ...link,
            id: "synthetic-far-link",
            transmitter: "synthetic-far",
          })),
        ],
      });
      worker.onmessage?.({
        data: {
          revision: 2,
          positions: [
            ["synthetic-a", { x: -20, y: 0, protocol: "meshtastic" }],
            [anchor.id, { x: -14, y: 0, protocol: "meshtastic" }],
            ["synthetic-far", { x: -900, y: 0, protocol: "meshtastic" }],
          ],
        },
      });
      const named = () =>
        sigma.graph.filterNodes((_id, { nameSide }) => Boolean(nameSide));
      const style = sigma.styles?.nodes as unknown as {
        labelVisibility: (attributes: object) => string;
      };
      // The marker of the first radio is in the way of the second name.
      expect(named()).toEqual(["synthetic-a", "synthetic-far"]);
      sigma.camera.setState({ x: 0.86, ratio: 0.03 });
      expect(named()).toEqual(
        expect.arrayContaining(["synthetic-a", anchor.id]),
      );
      expect(named()).not.toContain("synthetic-far");
      renderer.reset();
      expect(named()).toEqual(["synthetic-a", "synthetic-far"]);
      expect(style.labelVisibility({ nameSide: "above" })).toBe("visible");
      expect(style.labelVisibility({})).toBe("hidden");
    } finally {
      renderer.dispose();
    }
  });
});

describe("the topology owns its renderer, worker, observer, and timer", () => {
  it("releases each of them exactly once", () => {
    const { renderer, states, sigma, worker, observer } = fixture();
    expect(worker.requests).toHaveLength(1);
    const reported = states.length;
    renderer.dispose();
    renderer.dispose();
    expect(sigma.kill).toHaveBeenCalledOnce();
    expect(worker.terminate).toHaveBeenCalledOnce();
    expect(observer.disconnect).toHaveBeenCalledOnce();
    expect([...sigma.listeners.values()].map((item) => item.size)).toEqual([
      0, 0, 0, 0,
    ]);
    expect(sigma.camera.listeners.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
    // An answer that was already on its way must not draw into a released renderer.
    worker.onmessage?.({ data: { revision: 1, positions: [] } });
    expect(sigma.scheduleRefresh).not.toHaveBeenCalled();
    expect(states).toHaveLength(reported);
  });

  it("releases the renderer after a layout that timed out", () => {
    const { renderer, states, sigma, worker, observer } = fixture();
    vi.advanceTimersByTime(2_000);
    expect(states.at(-1)?.phase).toBe("failed");
    expect(worker.terminate).toHaveBeenCalledOnce();
    renderer.dispose();
    expect(sigma.kill).toHaveBeenCalledOnce();
    expect(observer.disconnect).toHaveBeenCalledOnce();
  });

  it("releases the renderer when the browser refuses its worker", () => {
    mocks.MockWorker.refused = true;
    expect(() => fixture()).toThrow("The worker was refused.");
    expect(mocks.MockSigma.instances[0]?.kill).toHaveBeenCalledOnce();
  });
});
