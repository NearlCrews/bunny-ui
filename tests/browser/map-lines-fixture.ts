import { Map as MapLibre } from "maplibre-gl";
import type {
  LineOwner,
  Scene,
  SceneLink,
  SceneNode,
} from "../../apps/web/src/rendering/contracts";
import { createMap } from "../../apps/web/src/rendering/map";
import "../../apps/web/src/styles/themes/light.css";
import "../../apps/web/src/styles/themes/dark.css";

/** A line of each kind that one owner can have. */
export const KINDS = [
  "mqtt",
  "faint",
  "unknown",
  "good",
  "strong",
  "traced",
  "open",
] as const;
export type Kind = (typeof KINDS)[number];

const container = document.createElement("div");
container.id = "map";
document.body.append(container);

// Observe the production renderer's MapLibre instance without exposing it to app code.
const maps: MapLibre[] = [];
const addControl = MapLibre.prototype.addControl;
MapLibre.prototype.addControl = function (...args) {
  maps.push(this);
  return addControl.apply(this, args);
};
let picked = "";
/** What the map drew after the last `lay`. */
let image: ImageData;
let scene: Scene = {
  nodes: [],
  links: [],
  selected: null,
  showAllLinks: true,
};
const renderer = createMap(
  container,
  scene,
  {
    select() {},
    choose() {},
    report() {},
    selectLink: (id) => {
      picked = id;
    },
    empty: () => {
      picked = "nothing";
    },
  },
  "",
  0,
);
MapLibre.prototype.addControl = addControl;
const captured = maps[0];
if (!captured) throw new Error("MapLibre did not initialize the fixture map");
const map = captured;

const settled = (): Promise<void> =>
  new Promise((resolve) => {
    map.once("idle", () => resolve());
    map.triggerRepaint();
  });

async function show(next: Partial<Scene>): Promise<void> {
  scene = { ...scene, ...next };
  renderer.update(scene);
  await settled();
  await settled();
}

const SNR = { faint: -16, unknown: null, good: -5, strong: 5 };

/** Every kind of line for every owner, at the same places on the screen at each zoom. */
async function lay(zoom: number): Promise<void> {
  map.jumpTo({ center: [11, 45], zoom });
  const nodes: SceneNode[] = [];
  const links: SceneLink[] = [];
  const add = (id: string, x: number, y: number, own = false): void => {
    const { lng, lat } = map.unproject([x, y]);
    nodes.push({
      id,
      name: id,
      protocol: "meshtastic",
      // A watched radio never joins a group.
      watched: true,
      own,
      freshness: "fresh",
      position: { longitude: lng, latitude: lat },
    });
  };
  add("opened", 820, 370);
  KINDS.forEach((kind, row) => {
    const y = 40 + row * 105;
    add(`other-${kind}`, 40, y);
    add(`other-${kind}-end`, 380, y + 20);
    add(`own-${kind}`, 430, y, true);
    add(`own-${kind}-end`, 770, y + 20);
    add(`opened-${kind}-end`, 1160, y);
    for (const owner of ["own", "opened", "other"] satisfies LineOwner[])
      links.push({
        id: `${owner}-${kind}`,
        transmitter: owner === "opened" ? "opened" : `${owner}-${kind}`,
        receiver: `${owner}-${kind}-end`,
        evidence:
          kind === "mqtt"
            ? "traceroute_mqtt"
            : kind === "traced"
              ? "traceroute"
              : "local_reception",
        snr_db: SNR[kind as keyof typeof SNR] ?? (kind === "mqtt" ? null : -5),
      });
  });
  await show({ nodes, links, selected: "opened" });
  image = await picture();
}

/** The picture as the map drew it, in device pixels. */
function picture(): Promise<ImageData> {
  return new Promise((resolve, reject) => {
    map.once("render", () => {
      const source = map.getCanvas();
      const canvas = new OffscreenCanvas(source.width, source.height);
      const context = canvas.getContext("2d");
      if (!context) return reject(new Error("The browser has no 2D canvas"));
      context.drawImage(source, 0, 0);
      resolve(context.getImageData(0, 0, canvas.width, canvas.height));
    });
    map.triggerRepaint();
  });
}

interface Part {
  painted: boolean;
  length: number;
  /** The middle of this part, in CSS pixels. */
  x: number;
  y: number;
}

/** The painted and the clear parts along the middle of a line, without cut ones. */
function parts(id: string): Part[] {
  const link = scene.links.find((item) => item.id === id);
  const [from, to] = [link?.transmitter, link?.receiver].map((end) => {
    const place = scene.nodes.find((node) => node.id === end)?.position;
    return place && map.project([place.longitude, place.latitude]);
  });
  if (!from || !to) throw new Error(`No such line: ${id}`);
  const ratio = image.width / container.clientWidth;
  const length = from.dist(to);
  const place = (offset: number) => ({
    x: from.x + ((to.x - from.x) * offset) / length,
    y: from.y + ((to.y - from.y) * offset) / length,
  });
  const brightness = (offset: number): number => {
    const { x, y } = place(offset);
    const at =
      4 * (Math.floor(y * ratio) * image.width + Math.floor(x * ratio));
    return [0, 1, 2].reduce((sum, i) => sum + (image.data[at + i] ?? 0), 0);
  };
  const step = 1 / (4 * ratio);
  // The markers cover both ends, and the opened lines run together near one of them.
  const start = 100;
  const values: number[] = [];
  for (let at = start; at < length - 40; at += step)
    values.push(brightness(at));
  const least = Math.min(...values);
  const most = Math.max(...values);
  const lightCasing = document.documentElement.dataset.theme === "light";
  const runs: { painted: boolean; from: number; to: number }[] = [];
  for (const [index, value] of values.entries()) {
    const painted =
      most - least < 60 || value > (least + most) / 2 !== lightCasing;
    const at = start + index * step;
    const last = runs.at(-1);
    if (last?.painted === painted) last.to = at + step;
    else runs.push({ painted, from: at, to: at + step });
  }
  return (runs.length > 2 ? runs.slice(1, -1) : runs).map((run) => ({
    painted: run.painted,
    length: run.to - run.from,
    ...place((run.from + run.to) / 2),
  }));
}

const fixture = { map, lay, parts, picked: () => picked };
declare global {
  interface Window {
    lines: typeof fixture;
  }
}
map.once("idle", async () => {
  // The map frames its first radios once, and then leaves the camera alone.
  await lay(10);
  window.lines = fixture;
});
