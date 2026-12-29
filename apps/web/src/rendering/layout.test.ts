import { describe, expect, it, vi } from "vitest";
import { rendererFixture } from "./fixtures";
import {
  componentLayout,
  createLayout,
  type LayoutRequest,
  MIN_SPACING,
} from "./layout";
import { prepareScene } from "./scene";

describe("bounded topology layout", () => {
  it("lays out the scale fixture without protocol bridges and preserves existing positions on updates", () => {
    const scene = rendererFixture();
    const prepared = prepareScene(scene, "topology");
    const request: LayoutRequest = {
      revision: 1,
      nodes: prepared.nodes,
      links: prepared.layoutLinks,
    };
    const initial = componentLayout(request);
    expect(initial.size).toBe(5_000);
    expect(componentLayout(request)).toEqual(initial);
    for (const node of scene.nodes) {
      const point = initial.get(node.id);
      if (node.protocol === "meshtastic") expect(point?.x).toBeLessThan(0);
      else expect(point?.x).toBeGreaterThan(0);
    }
    const next = componentLayout(
      {
        ...request,
        nodes: [
          ...request.nodes,
          { id: "synthetic-added", protocol: "meshtastic" },
        ],
        links: [
          ...request.links,
          {
            transmitter: request.nodes[1]?.id ?? "",
            receiver: "synthetic-added",
          },
        ],
      },
      initial,
    );
    for (const [id, position] of initial)
      expect(next.get(id)).toEqual(position);
    expect(next.has("synthetic-added")).toBe(true);
    const added = next.get("synthetic-added");
    expect(added?.x).toBeLessThan(0);
  });

  it("lays out connected components by BFS depth and radial subtrees rather than a square grid", () => {
    const request: LayoutRequest = {
      revision: 1,
      nodes: [
        { id: "hub", protocol: "meshtastic" },
        { id: "b1", protocol: "meshtastic" },
        { id: "b2", protocol: "meshtastic" },
        { id: "b3", protocol: "meshtastic" },
        { id: "b4", protocol: "meshtastic" },
        { id: "leaf-1", protocol: "meshtastic" },
        { id: "leaf-2", protocol: "meshtastic" },
        { id: "tri-a", protocol: "meshcore" },
        { id: "tri-b", protocol: "meshcore" },
        { id: "tri-c", protocol: "meshcore" },
        { id: "iso-a", protocol: "meshcore" },
        { id: "iso-b", protocol: "meshcore" },
      ],
      links: [
        { transmitter: "hub", receiver: "b1" },
        { transmitter: "hub", receiver: "b2" },
        { transmitter: "hub", receiver: "b3" },
        { transmitter: "hub", receiver: "b4" },
        { transmitter: "b1", receiver: "leaf-1" },
        { transmitter: "b1", receiver: "leaf-2" },
        { transmitter: "tri-a", receiver: "tri-b" },
        { transmitter: "tri-b", receiver: "tri-c" },
        { transmitter: "tri-c", receiver: "tri-a" },
        { transmitter: "iso-a", receiver: "iso-b" },
      ],
    };
    const positions = componentLayout(request);
    const reversed = componentLayout({
      ...request,
      links: [...request.links].reverse(),
    });
    expect(reversed).toEqual(positions);

    const hub = positions.get("hub");
    const b1 = positions.get("b1");
    const b2 = positions.get("b2");
    const leaf1 = positions.get("leaf-1");
    expect(hub && b1 && b2 && leaf1).toBeTruthy();
    if (hub && b1 && b2 && leaf1) {
      const depth1A = Math.hypot(b1.x - hub.x, b1.y - hub.y);
      const depth1B = Math.hypot(b2.x - hub.x, b2.y - hub.y);
      const depth2 = Math.hypot(leaf1.x - hub.x, leaf1.y - hub.y);
      expect(Math.abs(depth1A - depth1B)).toBeLessThan(0.5);
      expect(depth2).toBeGreaterThan(depth1A + 5);
    }

    const triA = positions.get("tri-a");
    const triB = positions.get("tri-b");
    const triC = positions.get("tri-c");
    if (triA && triB && triC) {
      const area = Math.abs(
        (triB.x - triA.x) * (triC.y - triA.y) -
          (triB.y - triA.y) * (triC.x - triA.x),
      );
      expect(area).toBeGreaterThan(10);
    }

    const box = (ids: string[]) => {
      const points = ids.flatMap((id) => positions.get(id) ?? []);
      expect(points).toHaveLength(ids.length);
      const xs = points.map(({ x }) => x);
      const ys = points.map(({ y }) => y);
      return {
        left: Math.min(...xs),
        right: Math.max(...xs),
        bottom: Math.min(...ys),
        top: Math.max(...ys),
      };
    };
    const triangle = box(["tri-a", "tri-b", "tri-c"]);
    const pair = box(["iso-a", "iso-b"]);
    expect(
      Math.max(
        pair.bottom - triangle.top,
        triangle.bottom - pair.top,
        pair.left - triangle.right,
        triangle.left - pair.right,
      ),
    ).toBeGreaterThan(10);

    const updated = componentLayout(
      {
        revision: 2,
        nodes: [...request.nodes, { id: "leaf-3", protocol: "meshtastic" }],
        links: [...request.links, { transmitter: "b2", receiver: "leaf-3" }],
      },
      positions,
    );
    const leaf3 = updated.get("leaf-3");
    expect(leaf3 && b2).toBeTruthy();
    if (leaf3 && b2) {
      expect(leaf3.x).toBeLessThan(0);
      expect(Math.hypot(leaf3.x - b2.x, leaf3.y - b2.y)).toBeLessThan(30);
    }
  });

  it("keeps radios at their place, until the mesh is much larger", () => {
    const layout = createLayout();
    const star = (count: number): LayoutRequest => ({
      revision: 1,
      nodes: Array.from({ length: count + 1 }, (_, index) => ({
        id: `r${index}`,
        protocol: "meshtastic",
      })),
      links: Array.from({ length: count }, (_, index) => ({
        transmitter: "r0",
        receiver: `r${index + 1}`,
      })),
    });
    const first = layout(star(10));
    const more = layout(star(14));
    for (const [id, point] of first) expect(more.get(id)).toEqual(point);
    const many = layout(star(30));
    expect(many).toEqual(componentLayout(star(30)));
    // Each one of the 30 neighbors stands at the same distance.
    const root = many.get("r0");
    const far = [...many]
      .filter(([id]) => id !== "r0")
      .map(([, { x, y }]) =>
        Math.hypot(x - (root?.x ?? 0), y - (root?.y ?? 0)),
      );
    expect(Math.max(...far) - Math.min(...far)).toBeLessThan(0.1);
    for (const points of [first, more, many]) {
      const all = [...points.values()];
      all.forEach((a, index) => {
        for (const b of all.slice(index + 1))
          expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThanOrEqual(
            MIN_SPACING - 0.02,
          );
      });
    }
  });

  it("gives radios without a line their own places", () => {
    const nodes = ["own", "selected", "third"].map((id) => ({
      id,
      protocol: "meshcore" as const,
    }));
    const points = [
      ...componentLayout({ revision: 1, nodes, links: [] }).values(),
    ];
    expect(new Set(points.map(({ x, y }) => `${x} ${y}`)).size).toBe(3);
  });

  it("draws anew when finding places in the present drawing takes too long", () => {
    const layout = createLayout();
    const pair = (count: number): LayoutRequest => ({
      revision: 1,
      nodes: Array.from({ length: count }, (_, index) => ({
        id: `r${index}`,
        protocol: "meshtastic",
      })),
      links: [{ transmitter: "r0", receiver: "r1" }],
    });
    layout(pair(4));
    const clock = vi
      .spyOn(performance, "now")
      .mockReturnValueOnce(0)
      .mockReturnValue(201);
    try {
      expect(layout(pair(5))).toEqual(componentLayout(pair(5)));
    } finally {
      clock.mockRestore();
    }
  });

  it("rejects oversized input and stops work beyond its time budget", () => {
    expect(() =>
      componentLayout({
        revision: 1,
        nodes: Array.from({ length: 10_001 }, (_, index) => ({
          id: String(index),
          protocol: "meshtastic",
        })),
        links: [],
      }),
    ).toThrow("input exceeds");
    const clock = vi
      .spyOn(performance, "now")
      .mockReturnValueOnce(0)
      .mockReturnValue(201);
    try {
      expect(() =>
        componentLayout({ revision: 1, nodes: [], links: [] }),
      ).toThrow("200 ms");
    } finally {
      clock.mockRestore();
    }
  });
});
