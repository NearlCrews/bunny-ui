import { describe, expect, it } from "vitest";
import type { Scene } from "./contracts";
import {
  boxesMeet,
  FARTHEST_VIEW,
  frameGraph,
  markerScale,
  markersOf,
  nameBox,
  placeNames,
  projectGraph,
} from "./graph-view";
import { componentLayout } from "./layout";
import { prepareScene } from "./scene";

type Pair = [from: number, to: number];

/** Radios with names of many lengths. The first one is the own radio. */
function sceneOf(count: number, pairs: Pair[]): Scene {
  return {
    nodes: Array.from({ length: count }, (_, index) => ({
      id: `radio-${String(index).padStart(3, "0")}`,
      name: `Synthetic ${"radio on the hill ".repeat(3).slice(0, (index * 7) % 20)}${index}`,
      protocol: "meshtastic",
      watched: index === 5,
      own: index === 0,
      freshness: "fresh",
      position: null,
    })),
    links: pairs.map(([from, to], index) => ({
      id: `link-${index}`,
      transmitter: `radio-${String(from).padStart(3, "0")}`,
      receiver: `radio-${String(to).padStart(3, "0")}`,
      evidence: "neighbor_report",
      snr_db: null,
    })),
    selected: null,
    showAllLinks: false,
  };
}

const range = (count: number): number[] =>
  Array.from({ length: count }, (_, index) => index);
/** 250 radios: a tree, and 151 more lines between radios near each other. */
const large: Pair[] = [
  ...range(249).map((index): Pair => [index + 1, Math.floor(index / 3)]),
  ...range(151).map((index): Pair => [index + 60, index + 61]),
];
const scenes: Record<string, Scene> = {
  "a star of 30 neighbors": sceneOf(
    31,
    range(30).map((index) => [index + 1, 0]),
  ),
  "a chain of 12": sceneOf(
    12,
    range(11).map((index) => [index, index + 1]),
  ),
  "a ring of 9": sceneOf(
    9,
    range(9).map((index) => [index, (index + 1) % 9]),
  ),
  "one pair": sceneOf(2, [[0, 1]]),
  "nine pairs": sceneOf(
    18,
    range(9).map((index) => [index * 2, index * 2 + 1]),
  ),
  "a small mesh of 25": sceneOf(
    25,
    range(24).map((index) => [index + 1, Math.floor(index / 4)]),
  ),
  "250 radios with 400 lines": sceneOf(250, large),
};
/** What the panel leaves free at 1280 by 800, and the sheet at 390 by 844. */
const areas = { desktop: [880, 740], phone: [390, 420] } as const;

function open(scene: Scene, [width, height]: readonly [number, number]) {
  const prepared = prepareScene(scene, "topology");
  const positions = componentLayout({
    revision: 1,
    nodes: prepared.nodes,
    links: prepared.layoutLinks,
    aspect: width / height,
  });
  const frame = frameGraph(positions.values(), width, height);
  const markers = markersOf(
    scene,
    prepared,
    positions,
    frame,
    (text) => text.length * 6.5,
  );
  const look = (camera: { x: number; y: number; ratio: number }) => {
    const project = projectGraph(frame, camera);
    const names = placeNames(markers, frame, camera);
    const drawn = markers.map((marker) => ({
      ...marker,
      point: project(marker),
      size: marker.size / markerScale(camera.ratio),
      side: names.get(marker.id),
    }));
    const boxes = drawn.flatMap(({ id, point, size, textWidth, side }) =>
      side ? [{ id, box: nameBox(point, size, textWidth, side) }] : [],
    );
    return { drawn, boxes, names };
  };
  return { look, markers };
}

const whole = { x: 0.5, y: 0.5, ratio: 1 };
const views = [
  { ...whole, ratio: FARTHEST_VIEW },
  whole,
  { ...whole, ratio: 0.5 },
  { x: 0.41, y: 0.58, ratio: 0.3 },
  { ...whole, ratio: 0.1 },
];

describe.each(Object.entries(areas))("the graph on the %s", (_area, area) => {
  it.each(Object.entries(scenes))(
    "keeps names and radios of %s apart",
    (_name, scene) => {
      const { look } = open(scene, area);
      for (const view of views) {
        const { drawn, boxes } = look(view);
        boxes.forEach(({ id, box }, index) => {
          for (const other of boxes.slice(index + 1))
            expect(boxesMeet(box, other.box), `${id} and ${other.id}`).toBe(
              false,
            );
          for (const { id: other, point, size } of drawn)
            if (other !== id)
              expect(
                boxesMeet(box, {
                  left: point.x - size,
                  right: point.x + size,
                  top: point.y - size,
                  bottom: point.y + size,
                }),
                `${id} and the marker of ${other}`,
              ).toBe(false);
        });
        drawn.forEach((a, index) => {
          for (const b of drawn.slice(index + 1))
            expect(
              Math.hypot(a.point.x - b.point.x, a.point.y - b.point.y),
            ).toBeGreaterThan(a.size + b.size);
        });
      }
    },
  );

  it.each(Object.entries(scenes))(
    "shows every radio of %s at first",
    (_name, scene) => {
      for (const { point, size } of open(scene, area).look(whole).drawn) {
        expect(point.x - size).toBeGreaterThan(0);
        expect(point.x + size).toBeLessThan(area[0]);
        expect(point.y - size).toBeGreaterThan(0);
        expect(point.y + size).toBeLessThan(area[1]);
      }
    },
  );

  it("names more of the radios in view when the view comes nearer", () => {
    const { look } = open(scenes["250 radios with 400 lines"] as Scene, area);
    // The camera goes to the own radio, which has others around it.
    const side = Math.max(...area);
    const own = look(whole).drawn[0]?.point ?? { x: 0, y: 0 };
    const center = {
      x: 0.5 + (own.x - area[0] / 2) / side,
      y: 0.5 - (own.y - area[1] / 2) / side,
    };
    const part = (ratio: number): number => {
      const { drawn, names } = look({ ...center, ratio });
      const inView = drawn.filter(
        ({ point: { x, y } }) => x > 0 && y > 0 && x < area[0] && y < area[1],
      );
      return names.size / inView.length;
    };
    expect(part(0.5)).toBeGreaterThan(part(1));
    expect(part(0.2)).toBeGreaterThan(part(0.5));
    expect(part(0.1)).toBeGreaterThan(0.8);
  });

  it("names the own radio in a large mesh first", () => {
    const { names } = open(
      scenes["250 radios with 400 lines"] as Scene,
      area,
    ).look(whole);
    expect([...names.keys()][0]).toBe("radio-000");
  });
});

describe("a small mesh", () => {
  it.each([
    "a chain of 12",
    "a ring of 9",
    "one pair",
    "nine pairs",
    "a small mesh of 25",
  ])("shows every name of %s where there is room", (name) => {
    const scene = scenes[name] as Scene;
    expect(open(scene, areas.desktop).look(whole).names.size).toBe(
      scene.nodes.length,
    );
  });
});

it("marks a radio that needs a look without a color", () => {
  const scene = sceneOf(2, [[0, 1]]);
  const [first, second] = scene.nodes;
  const { markers } = open(
    {
      ...scene,
      nodes: [{ ...first, look: true }, second] as Scene["nodes"],
    },
    areas.desktop,
  );
  const names = markers.map(({ label }) => label.startsWith("! "));
  expect(names).toEqual([true, false]);
});

it("keeps a name at its side while the view moves", () => {
  const { markers } = open(
    scenes["a star of 30 neighbors"] as Scene,
    areas.desktop,
  );
  const frame = frameGraph(markers, ...areas.desktop);
  const before = placeNames(markers, frame, whole);
  const after = placeNames(markers, frame, { ...whole, x: 0.51 }, before);
  const same = [...before].filter(([id, side]) => after.get(id) === side);
  expect(same.length).toBeGreaterThan(before.size * 0.8);
});
