import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { MapOverlay, Place } from "./contracts";
import type { Flight, Leg } from "./flight";
import { createPacketPlayer } from "./packet-player";

vi.mock("./colors", () => ({
  rendererColors: () => ({
    line: "line",
    lineOther: "other line",
    lineOpened: "opened line",
    lineTrace: "trace line",
    lineLost: "lost line",
    backplate: "edge",
  }),
}));
vi.mock("../shared/theme", () => ({ onThemeChange: () => () => {} }));

let lessMotion = false;
let frames = 0;
let zoom = 11;
let canvas: {
  dataset: Record<string, string>;
  remove: ReturnType<typeof vi.fn>;
  drawn: number;
  /** How much of each line color was painted, in the order of the strokes. */
  alphas: Record<string, number[]>;
  /** The color and the dashes of every stroke. */
  strokes: Set<string>;
  widths: Set<number>;
  mqttWidths: Set<number>;
  /** The color, the mark, and the place of every question. */
  questions: Set<string>;
  /** The color and the width of every stroke around a circle. */
  rings: string[];
};
let rest: ((resting: boolean) => void) | null = null;

const radios = new Map<string, Place>(
  ["a", "b", "c"].map((id, index) => [
    id,
    { longitude: index * 100, latitude: 0 },
  ]),
);
const overlay = (): MapOverlay => ({
  mount: () => {},
  places: async (ids) => new Map([...radios].filter(([id]) => ids.has(id))),
  project: ({ longitude, latitude }) => ({ x: longitude, y: latitude }),
  zoomLevel: () => zoom,
  follow: (listener) => {
    rest = listener;
    return () => {
      rest = null;
    };
  },
  calm: () => {},
  reveal: vi.fn(),
});
const isOwn = (id: string): boolean => id === "a";
const flight = (id: string, to = "b", known = true): Flight => ({
  id,
  origin: "a",
  steps: [[{ from: "a", to, known }]],
});

beforeEach(() => {
  vi.useFakeTimers();
  lessMotion = false;
  frames = 0;
  zoom = 11;
  vi.stubGlobal("devicePixelRatio", 1);
  vi.stubGlobal("requestAnimationFrame", (run: (now: number) => void) => {
    frames += 1;
    return setTimeout(() => run(performance.now()), 16);
  });
  vi.stubGlobal("cancelAnimationFrame", clearTimeout);
  vi.stubGlobal("getComputedStyle", () => ({ fontFamily: "sans-serif" }));
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("reduced-motion") && lessMotion,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  vi.stubGlobal("document", {
    createElement: () => {
      let color = "";
      let dashes: number[] = [];
      let width = 0;
      let fill = "";
      let round = false;
      let alpha = 1;
      const context = new Proxy(
        {},
        {
          get: (_target, name) => (value: unknown, x: unknown) => {
            if (name === "setLineDash") dashes = value as number[];
            if (name === "beginPath") round = false;
            if (name === "arc") round = true;
            if (name === "fillText")
              canvas.questions.add(`${fill} ${value} ${x}`);
            if (name !== "stroke") return;
            if (round) canvas.rings.push(`${color} ${width}`);
            canvas.drawn += 1;
            canvas.strokes.add(`${color} ${dashes.join(" ")}`.trim());
            if (color !== "edge") {
              canvas.alphas[color] = [...(canvas.alphas[color] ?? []), alpha];
              if (dashes[0] === 0) canvas.mqttWidths.add(width);
              else canvas.widths.add(width);
            }
          },
          set: (_target, name, value: string | number) => {
            if (name === "strokeStyle") color = String(value);
            if (name === "fillStyle") fill = String(value);
            if (name === "globalAlpha") alpha = Number(value);
            if (name === "lineWidth") width = Number(value);
            return true;
          },
        },
      );
      canvas = Object.assign(
        {
          dataset: {},
          drawn: 0,
          alphas: {},
          strokes: new Set<string>(),
          widths: new Set<number>(),
          mqttWidths: new Set<number>(),
          questions: new Set<string>(),
          rings: [] as string[],
          clientWidth: 400,
          clientHeight: 300,
          setAttribute: () => {},
          getContext: () => context,
        },
        { remove: vi.fn() },
      );
      return canvas;
    },
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** Frames that ran in this time. */
async function run(milliseconds: number): Promise<number> {
  const before = frames;
  await vi.advanceTimersByTimeAsync(milliseconds);
  return frames - before;
}

it("draws a packet with its record, and then stops completely", async () => {
  const started: string[] = [];
  const player = createPacketPlayer(overlay(), isOwn, (id) => started.push(id));
  expect(await run(500)).toBe(0);
  player.play(flight("one", "b", false));
  await run(500);
  expect(started).toEqual(["one"]);
  expect(canvas.dataset).toMatchObject({ moving: "1", paths: "a unknown b" });
  expect(canvas.drawn).toBeGreaterThan(0);
  await run(5_000);
  expect(canvas.dataset).toMatchObject({ moving: "0", paths: "" });
  expect(await run(5_000)).toBe(0);
  player.dispose();
  expect(canvas.remove).toHaveBeenCalled();
});

it("moves at most three packets, and lets at most five wait", async () => {
  const started: string[] = [];
  const player = createPacketPlayer(overlay(), isOwn, (id) => started.push(id));
  const taken = Array.from({ length: 12 }, (_, index) =>
    player.play({
      id: String(index),
      origin: "a",
      // Long enough to still move when the next ones start.
      steps: Array.from({ length: 9 }, () => [
        { from: "a", to: "b", known: false },
      ]),
    }),
  );
  expect(taken.filter(Boolean)).toHaveLength(8);
  expect(started).toEqual(["0"]);
  await run(1_100);
  expect(started).toEqual(["0", "1"]);
  await run(5_000);
  expect(started).toEqual(["0", "1", "2"]);
  expect(canvas.dataset.moving).toBe("3");
  player.stop();
  expect(canvas.dataset.moving).toBe("0");
  await run(20_000);
  expect(started).toHaveLength(3);
  player.dispose();
});

it("shows the whole path without movement when the device asks for less", async () => {
  lessMotion = true;
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.play(flight("one"));
  expect(await run(1_000)).toBeLessThanOrEqual(2);
  expect(canvas.dataset.paths).toBe("a to b");
  await run(1_000);
  expect(canvas.dataset.paths).toBe("");
  player.dispose();
});

it("points to an asked radio until it answers, or for a minute", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  const ask = (id: string): Flight => ({
    id,
    origin: "a",
    steps: [],
    asks: "c",
  });
  player.play(ask("one"));
  await run(5_000);
  expect(canvas.dataset).toMatchObject({ moving: "0", asked: "a to c" });
  expect(canvas.strokes).toContain("line 2 8");
  // The line rests, so nothing is drawn again.
  expect(await run(5_000)).toBe(0);
  player.play({ ...flight("reply", "b"), answers: "one" });
  await run(100);
  expect(canvas.dataset.asked).toBe("");
  player.play(ask("two"));
  await run(5_000);
  expect(canvas.dataset.asked).toBe("a to c");
  await run(60_000);
  expect(canvas.dataset.asked).toBe("");
  player.play(ask("three"));
  await run(5_000);
  player.stop();
  expect(canvas.dataset.asked).toBe("");
  player.dispose();
});

it("names the drawn request until the answer finishes or the request expires", async () => {
  const visible = vi.fn();
  const player = createPacketPlayer(overlay(), isOwn, () => {}, visible);
  const request = { id: "request", origin: "a", asks: "c", steps: [] };
  player.play(request);
  await run(5_000);
  expect(visible.mock.lastCall).toEqual([request]);
  const answer = { ...flight("reply"), answers: request.id };
  player.play(answer);
  await run(100);
  expect(visible.mock.lastCall).toEqual([answer]);
  await run(5_000);
  expect(visible.mock.lastCall).toEqual([null]);
  player.play(request);
  await run(60_100);
  expect(visible.mock.lastCall).toEqual([null]);
  player.dispose();
});

it("keeps a traced route on the map, and draws it again only with the map", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({
    from: "a",
    to: "c",
    legs: null,
    sending: true,
    moving: false,
  });
  await run(100);
  expect(canvas.dataset).toMatchObject({ trace: "asked", paths: "" });
  await run(4_000);
  expect(await run(5_000)).toBe(0);
  player.trace({
    from: "a",
    to: "c",
    legs: [
      { from: "a", to: "b", known: true },
      { from: "b", to: "gone", known: true },
      { from: "b", to: "c", known: false },
    ],
    sending: false,
    moving: true,
  });
  await run(10_000);
  expect(canvas.dataset).toMatchObject({
    trace: "answered",
    paths: "a to b, b unknown c",
  });
  expect(await run(5_000)).toBe(0);
  const before = frames;
  rest?.(true);
  await run(1_000);
  expect(frames - before).toBeLessThanOrEqual(2);
  expect(frames).toBeGreaterThan(before);
  player.trace(null);
  await run(100);
  expect(canvas.dataset).toMatchObject({ trace: "", paths: "" });
  player.dispose();
});

it("settles a moving traceroute when live playback stops", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({
    from: "a",
    to: "c",
    legs: [
      { from: "a", to: "b", known: true },
      { from: "b", to: "c", known: true },
    ],
    sending: false,
    moving: true,
  });
  await run(100);
  player.stop();
  await run(100);
  expect(canvas.dataset.paths).toBe("a to b, b to c");
  expect(await run(1000)).toBe(0);
  player.dispose();
});

it.each([true, false])(
  "draws each hop of a route by its own way, moving: %s",
  async (moving) => {
    const player = createPacketPlayer(overlay(), isOwn, () => {});
    const trace = (legs: Leg[]) =>
      player.trace({ from: "a", to: "c", legs, sending: false, moving });
    trace([{ from: "a", to: "b", known: true, snr_db: -1 }]);
    await run(5_000);
    // The orange of a request in progress ends with the hop.
    const settled = (): string[] => [...canvas.strokes].sort();
    canvas.strokes.clear();
    rest?.(false);
    await run(100);
    expect(settled()).toEqual(["edge", "line"]);
    canvas.strokes.clear();
    trace([
      { from: "a", to: "b", known: true, snr_db: -1 },
      { from: "b", to: "c", known: true, mqtt: true },
      { from: "c", to: "a", known: false },
    ]);
    await run(10_000);
    expect(canvas.dataset.paths).toBe("a to b, b mqtt c, c unknown a");
    expect(lineColors().includes("trace line")).toBe(moving);
    canvas.strokes.clear();
    rest?.(false);
    await run(100);
    // Only the edge of the dots over MQTT is one whole line.
    expect(settled()).toEqual([
      "edge",
      "edge 2 8",
      "line",
      "line 2 8",
      // The arrow of a hop over MQTT is whole.
      "opened line",
      "opened line 0 8",
    ]);
    player.dispose();
  },
);

it("keeps the pattern of a settled trace with no measured signal, and widens it when zooming out", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({
    from: "a",
    to: "b",
    legs: [{ from: "a", to: "b", known: true }],
    sending: false,
    moving: false,
  });
  await run(100);
  expect(canvas.strokes).toEqual(new Set(["edge", "line"]));
  expect(Math.max(...canvas.widths)).toBe(3);
  canvas.widths.clear();
  zoom = 10.15;
  rest?.(false);
  await run(100);
  expect(Math.max(...canvas.widths)).toBeCloseTo(4.45);
  canvas.widths.clear();
  zoom = 9;
  rest?.(false);
  await run(100);
  expect(Math.max(...canvas.widths)).toBeCloseTo(6.45);
  canvas.widths.clear();
  zoom = Number.NaN;
  rest?.(false);
  await run(100);
  expect(Math.max(...canvas.widths)).toBe(3);
  player.dispose();
});

it("keeps the MQTT playback stroke at the route width when zoomed out", async () => {
  zoom = 9;
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({
    from: "a",
    to: "b",
    legs: [{ from: "a", to: "b", known: true, mqtt: true }],
    sending: false,
    moving: false,
  });
  await run(100);
  expect(canvas.mqttWidths).toEqual(new Set([7.2]));
  player.dispose();
});

it("uses the reported signal of each hop to size a settled trace", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({
    from: "a",
    to: "c",
    legs: [
      { from: "a", to: "b", known: true, snr_db: -16 },
      { from: "b", to: "c", known: true, snr_db: 0 },
    ],
    sending: false,
    moving: false,
  });
  await run(100);
  expect([...canvas.widths].some((width) => Math.abs(width - 2.5) < 0.01)).toBe(
    true,
  );
  expect(Math.max(...canvas.widths)).toBe(5);
  player.dispose();
});

it("keeps a requested route visible during and after playback with either traffic line hidden", async () => {
  const mapOverlay = overlay();
  const player = createPacketPlayer(mapOverlay, isOwn, () => {});
  player.setVisibility({ radio: false, mqtt: false });
  player.trace({
    from: "a",
    to: "a",
    legs: [
      { from: "a", to: "b", known: true, snr_db: -1 },
      { from: "b", to: "c", known: true, mqtt: true },
      { from: "c", to: "a", known: false, transportUnknown: true },
    ],
    sending: false,
    moving: true,
  });
  expect(await run(100)).toBeGreaterThan(1);
  expect(canvas.dataset.paths).toBe("a to b, b mqtt c, c unknown a");
  await run(10_000);
  // The route goes back to its start here, so nothing on it is an opened radio.
  expect(canvas.strokes.has("other line 0 8")).toBe(true);
  expect(canvas.strokes.has("line")).toBe(true);
  for (const flags of [
    { radio: true, mqtt: false },
    { radio: false, mqtt: true },
    { radio: true, mqtt: true },
  ]) {
    player.setVisibility(flags);
    canvas.strokes.clear();
    await run(100);
    expect(canvas.dataset.paths).toBe("a to b, b mqtt c, c unknown a");
    expect(canvas.strokes.has("other line 0 8")).toBe(true);
    expect(canvas.strokes.has("line")).toBe(true);
  }
  expect(mapOverlay.reveal).toHaveBeenCalledTimes(1);
  player.dispose();
});

it("keeps observations of traceroutes visible while filtering ordinary packets", async () => {
  lessMotion = true;
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.setVisibility({ radio: false, mqtt: false });
  player.play(flight("ordinary"));
  await run(100);
  expect(canvas.dataset.paths).toBe("");
  expect(canvas.strokes.size).toBe(0);
  player.play({
    id: "trace",
    traced: true,
    origin: "a",
    steps: [
      [{ from: "a", to: "b", known: true }],
      [{ from: "b", to: "c", known: true, mqtt: true }],
    ],
  });
  await run(1_100);
  expect(canvas.dataset.paths).toBe("a to b, b mqtt c");
  expect(canvas.strokes.has("trace line 0 8")).toBe(true);
  player.dispose();
});

it("hides an unclassified question line without dismissing its request caption", async () => {
  const visible = vi.fn();
  const player = createPacketPlayer(overlay(), isOwn, () => {}, visible);
  const request = { id: "ask", origin: "a", steps: [], asks: "c" };
  player.setVisibility({ radio: false, mqtt: false });
  player.play(request);
  await run(500);
  expect(canvas.dataset.asked).toBe("");
  expect(canvas.strokes.size).toBe(0);
  expect(visible.mock.lastCall).toEqual([request]);
  player.setVisibility({ radio: true, mqtt: false });
  await run(100);
  expect(canvas.dataset.asked).toBe("");
  expect(canvas.strokes.size).toBe(0);
  player.setVisibility({ radio: true, mqtt: true });
  await run(100);
  expect(canvas.dataset.asked).toBe("a to c");
  expect(canvas.strokes.has("line 2 8")).toBe(true);
  player.dispose();
});

/** The colors of all strokes but the casing. */
const lineColors = (): string[] =>
  [
    ...new Set(
      [...canvas.strokes].map((stroke) => stroke.replace(/ [\d. ]+$/, "")),
    ),
  ]
    .filter((color) => color !== "edge")
    .sort();

it.each([false, true])(
  "colors an ordinary packet by whether a hop touches an own radio, over MQTT: %s",
  async (mqtt) => {
    lessMotion = true;
    const way = mqtt ? { mqtt: true as const } : {};
    for (const [origin, from, to, colors] of [
      ["a", "a", "b", ["line"]],
      // The ring belongs to the sender, and the hop to both of its ends.
      ["b", "b", "a", ["line", "other line"]],
      ["b", "b", "c", ["other line"]],
      [null, "b", "c", ["other line"]],
    ] as const) {
      const player = createPacketPlayer(overlay(), isOwn, () => {});
      player.play({
        id: "packet",
        origin,
        steps: [[{ from, to, known: true, ...way }]],
      });
      await run(100);
      expect(lineColors()).toEqual(colors);
      player.dispose();
    }
  },
);

it("uses one color for all of a traceroute, whoever sent it", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.play({
    id: "trace",
    traced: true,
    origin: "b",
    asks: "a",
    steps: [
      [{ from: "b", to: "c", known: true, mqtt: true }],
      [{ from: "c", to: "a", known: false }],
    ],
  });
  await run(10_000);
  expect(lineColors()).toEqual(["trace line"]);
  player.stop();
  canvas.strokes.clear();
  player.trace({
    from: "a",
    to: "c",
    legs: null,
    sending: true,
    moving: false,
  });
  await run(5_000);
  expect(lineColors()).toEqual(["trace line"]);
  player.dispose();
});

it("asks about the way halfway to a traced radio, and not for other requests", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.play({ id: "position", origin: "a", asks: "c", steps: [] });
  await run(5_000);
  expect(canvas.questions).toEqual(new Set());
  expect(lineColors()).toEqual(["line"]);
  player.stop();
  player.trace({
    from: "a",
    to: "c",
    legs: null,
    sending: false,
    moving: false,
  });
  await run(100);
  expect(canvas.questions).toEqual(new Set(["trace line ? 100"]));
  player.dispose();
});

it("draws a casing under every ring", async () => {
  lessMotion = true;
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.play({ id: "packet", origin: "a", steps: [] });
  await run(100);
  expect(canvas.rings).toEqual(["edge 7", "line 3"]);
  player.dispose();
});

const request = { from: "a", to: "c", legs: null, sending: false } as const;

/** What each color painted since the last look. */
function painted(): Record<string, number[]> {
  const { alphas } = canvas;
  canvas.alphas = {};
  canvas.questions.clear();
  return alphas;
}

it("fades a waiting request slowly out and in, and rests when it is paused", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  const drawn = await run(2_800);
  // A slow fade needs no more than twenty pictures in a second.
  expect(drawn).toBeGreaterThan(30);
  expect(drawn).toBeLessThan(60);
  const alphas = painted()["trace line"] ?? [];
  expect(Math.max(...alphas)).toBeGreaterThan(0.84);
  expect(Math.min(...alphas)).toBeCloseTo(0.34, 1);
  // No step is large enough to look like a flash.
  const lines = alphas.filter((_, index) => index % 2 === 0);
  for (const [index, alpha] of lines.slice(1).entries())
    expect(Math.abs(alpha - (lines[index] ?? 0))).toBeLessThan(0.1);
  player.trace({ ...request, moving: false });
  await run(100);
  expect(await run(5_000)).toBe(0);
  player.dispose();
});

it("fades to red with a cross when nobody answers", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  await run(1_000);
  painted();
  player.trace({ ...request, moving: false, end: "lost" });
  await run(450);
  const { "trace line": before = [], "lost line": after = [] } = painted();
  expect(before.length).toBeGreaterThan(5);
  expect(after[0]).toBeLessThan(0.1);
  expect(after.at(-1)).toBeGreaterThan(0.3);
  await run(1_000);
  painted();
  rest?.(false);
  await run(100);
  expect(canvas.questions).toEqual(new Set(["lost line × 100"]));
  expect(canvas.dataset.trace).toBe("lost");
  expect(Object.keys(painted())).toEqual(["lost line"]);
  expect(await run(5_000)).toBe(0);
  player.dispose();
});

it("keeps the question in the color of its owner when the answer names no way", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  await run(100);
  player.trace({ ...request, moving: false, end: "answered" });
  await run(2_000);
  painted();
  rest?.(false);
  await run(100);
  expect(canvas.questions).toEqual(new Set(["line ? 100"]));
  expect(Object.keys(painted())).toEqual(["line"]);
  player.dispose();
});

it("turns each hop from orange to the color of its owner as it arrives", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  await run(500);
  player.trace({
    from: "a",
    to: "c",
    legs: [{ from: "a", to: "c", known: true, mqtt: true }],
    end: "answered",
    sending: false,
    moving: true,
  });
  await run(800);
  expect(painted().line).toBeUndefined();
  await run(700);
  const { line = [] } = painted();
  expect(line[0]).toBeLessThan(0.2);
  expect(line.at(-1)).toBeGreaterThan(0.2);
  await run(5_000);
  painted();
  rest?.(false);
  await run(100);
  expect(Object.keys(painted())).toEqual(["line"]);
  expect(await run(5_000)).toBe(0);
  player.dispose();
});

it("shows how a request ended at once when the device asks for less motion", async () => {
  lessMotion = true;
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  await run(100);
  expect(await run(5_000)).toBe(0);
  painted();
  player.trace({ ...request, moving: false, end: "lost" });
  await run(100);
  expect(painted()).toEqual({ "lost line": [0.85, 1] });
  player.dispose();
});

it.each(["lost", "answered"] as const)(
  "shows an %s end at once while the updates are paused",
  async (end) => {
    const player = createPacketPlayer(overlay(), isOwn, () => {});
    player.trace({ ...request, moving: false, breathing: true });
    await run(1_000);
    player.trace({ ...request, moving: false });
    await run(100);
    painted();
    player.trace({ ...request, moving: false, end });
    await run(100);
    expect(painted()).toEqual({
      [end === "lost" ? "lost line" : "line"]: [0.85, 1],
    });
    expect(await run(5_000)).toBe(0);
    player.dispose();
  },
);

it("starts to wait again in orange after a request without an answer", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, end: "lost" });
  await run(100);
  painted();
  player.trace({ ...request, moving: false, breathing: true });
  await run(100);
  expect(canvas.dataset.trace).toBe("asked");
  expect(Object.keys(painted())).toEqual(["trace line"]);
  player.dispose();
});

it("does not fade the line of one request into the end of another", async () => {
  const player = createPacketPlayer(overlay(), isOwn, () => {});
  player.trace({ ...request, moving: false, breathing: true });
  await run(100);
  painted();
  player.trace({ ...request, to: "b", moving: false, end: "lost" });
  await run(100);
  expect(Object.keys(painted())).toEqual(["lost line"]);
  player.dispose();
});
