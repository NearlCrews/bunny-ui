import { describe, expect, it } from "vitest";
import type { SceneNode } from "./contracts";
import { aroundOwn } from "./map-data";
import { spreadNodes } from "./spread";

type Place = NonNullable<SceneNode["position"]>;
const radio = (
  id: string,
  position: Partial<Place> | null = {},
  extra: Partial<SceneNode> = {},
): SceneNode => ({
  id,
  name: id,
  protocol: "meshtastic",
  watched: false,
  position: position && { latitude: 44, longitude: -20, ...position },
  ...extra,
});

function meters(a: SceneNode, b: SceneNode): number {
  if (!a.position || !b.position) throw new Error("no place");
  const north = a.position.latitude - b.position.latitude;
  const east =
    (a.position.longitude - b.position.longitude) *
    Math.cos((a.position.latitude * Math.PI) / 180);
  return Math.hypot(north, east) * 111_195;
}
const closest = (nodes: readonly SceneNode[]): number =>
  Math.min(
    ...nodes.flatMap((a, index) =>
      nodes.slice(index + 1).map((b) => meters(a, b)),
    ),
  );
/** What one pixel covers at the closest zoom, at 44 degrees north. */
const CLOSEST = 0.22;

describe("radios that report the same place", () => {
  it("leaves every other radio where it is", () => {
    const nodes = [radio("a"), radio("b", { latitude: 45 }), radio("c", null)];
    expect(spreadNodes(nodes)).toEqual(nodes);
  });

  it.each([2, 3, 5, 28])("takes %i exact ones apart by zooming", (total) => {
    const nodes = spreadNodes(
      Array.from({ length: total }, (_, index) => radio(`r${index}`)),
    );
    expect(closest(nodes) / CLOSEST).toBeGreaterThan(48);
  });

  it.each([2, 5, 30])(
    "keeps %i rounded ones inside the area that they report",
    (total) => {
      const nodes = spreadNodes(
        Array.from({ length: total }, (_, index) =>
          radio(`r${index}`, { precision_m: 2900 }),
        ),
      );
      for (const node of nodes)
        expect(meters(node, radio("middle"))).toBeLessThan(2900);
      expect(closest(nodes)).toBeGreaterThan(300);
    },
  );

  it.each([
    ["wide", 0.05],
    ["small", 0.0012],
  ])("reads a %s area from its corners, as radios report it", (_, size) => {
    const precision_bounds = {
      west: -20 - size / 2,
      east: -20 + size / 2,
      south: 44 - size / 2,
      north: 44 + size / 2,
    };
    const nodes = spreadNodes(
      Array.from({ length: 6 }, (_, index) =>
        radio(`r${index}`, { precision_bounds }),
      ),
    );
    for (const { position } of nodes) {
      expect(position?.latitude).toBeGreaterThan(precision_bounds.south);
      expect(position?.latitude).toBeLessThan(precision_bounds.north);
      expect(position?.longitude).toBeGreaterThan(precision_bounds.west);
      expect(position?.longitude).toBeLessThan(precision_bounds.east);
    }
    // As far apart as the area allows, and not only at the closest zoom.
    expect(closest(nodes)).toBeGreaterThan((size * 111_195) / 5);
  });

  it("keeps the own radio in the middle, and the rest around it", () => {
    const own = radio("own", {}, { own: true });
    const [first, ...others] = spreadNodes([own, radio("a"), radio("b")]);
    expect(first).toBe(own);
    expect(closest([own, ...others])).toBeGreaterThan(19);
  });

  it("does not depend on the order of the answer", () => {
    const nodes = ["a", "b", "c"].map((id) => radio(id));
    const place = (list: SceneNode[]) =>
      spreadNodes(list).find(({ id }) => id === "b")?.position;
    expect(place([...nodes].reverse())).toEqual(place(nodes));
  });

  it("stays on the map at the date line and near a pole", () => {
    for (const place of [{ longitude: 180 }, { latitude: 85 }])
      for (const { position } of spreadNodes([
        radio("a", { precision_m: 5000, ...place }),
        radio("b", { precision_m: 5000, ...place }),
      ])) {
        expect(Math.abs(position?.longitude ?? 999)).toBeLessThanOrEqual(180);
        expect(position?.latitude).toBeLessThanOrEqual(85);
      }
  });
});

describe("the first picture of an own radio", () => {
  const far = Array.from({ length: 20 }, (_, index) =>
    radio(`far${index}`, { longitude: -20 + index }),
  );
  it("adds the nearest radios when few are heard directly", () => {
    const own = radio("own", {}, { own: true });
    expect(aroundOwn([...far, own]).map(({ id }) => id)).toEqual([
      "own",
      ...far.slice(0, 7).map(({ id }) => id),
    ]);
  });
  it("needs no others when many are heard directly", () => {
    const direct = far.map((node) => ({ ...node, direct: true }));
    const own = radio("own", {}, { own: true });
    expect(aroundOwn([...direct, own, radio("x")])).toHaveLength(21);
  });
});
