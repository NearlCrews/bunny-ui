import type {
  DrawnLink,
  LineOwner,
  RenderMode,
  Scene,
  SceneLink,
  SceneNode,
} from "./contracts";
import { spreadNodes } from "./spread";
import { isLinkTypeVisible } from "./traffic-visibility";

export const edgeLimit = 5_000;
export const nodeLimit = 10_000;
export type SceneFreshness = "fresh" | "stale" | "unknown";
export type EvidenceKind =
  "local" | "gateway" | "neighbor" | "route" | "inferred" | "other";
export const automaticLineLimit = 25;
/** In the graph the lines decide the places, so without them it says nothing. */
export const graphLineLimit = 500;
/** In a mesh of this size, a person knows every radio. */
export const SMALL_MESH = 25;
export type MarkerState = "own" | "look" | "fresh" | "old";

export function markerState(node: SceneNode): MarkerState {
  if (node.look) return "look";
  if (node.own) return "own";
  return node.freshness === "fresh" ? "fresh" : "old";
}

/** A radio that a group must not hide. */
export const isPinned = (scene: Scene, node: SceneNode): boolean =>
  node.id === scene.selected || node.watched || !!node.own || !!node.look;

/** This hop of a traced route went over MQTT, so neither radio heard the other one. */
export const isMqttHop = (link: Pick<SceneLink, "evidence">): boolean =>
  link.evidence === "traceroute_mqtt";

/** Finds the link whose page is open, in either direction. */
export function openLine(scene: Scene): (link: SceneLink) => boolean {
  const open = scene.links.find((item) => item.id === scene.selectedLink);
  return (link) =>
    !!open &&
    ((link.transmitter === open.transmitter &&
      link.receiver === open.receiver) ||
      (link.transmitter === open.receiver &&
        link.receiver === open.transmitter));
}

const pairOf = ({ transmitter, receiver }: SceneLink): string =>
  transmitter < receiver
    ? `${transmitter}\n${receiver}`
    : `${receiver}\n${transmitter}`;

const timeOf = (link: SceneLink): number =>
  Date.parse(link.observed_at ?? "") || 0;

/**
 * Two radios are joined by radio or over MQTT, never by both. Radios that heard
 * each other keep that, however old it is. A hop without a signal does not prove
 * that a radio heard it, so the newest hop decides.
 */
export function settledLinks<Link extends SceneLink>(
  links: readonly Link[],
): Link[] {
  const deciding = new Map<string, { heard: boolean; link: Link }>();
  for (const link of links) {
    const kind = evidenceKind(link.evidence);
    if (kind === "inferred") continue;
    const heard = kind !== "route" || link.snr_db !== null;
    const pair = pairOf(link);
    const known = deciding.get(pair);
    if (
      !known ||
      (heard && !known.heard) ||
      (heard === known.heard && timeOf(link) > timeOf(known.link))
    )
      deciding.set(pair, { heard, link });
  }
  return links.filter((link) => {
    const known = deciding.get(pairOf(link));
    return (
      !known ||
      evidenceKind(link.evidence) === "inferred" ||
      isMqttHop(link) === isMqttHop(known.link)
    );
  });
}

/** One direction can have several reports. The newest says how it is now. */
function newestLinks(links: readonly SceneLink[]): Iterable<SceneLink> {
  const newest = new Map<string, SceneLink>();
  for (const link of settledLinks(links)) {
    if (evidenceKind(link.evidence) === "inferred") continue;
    const direction = `${link.transmitter}\n${link.receiver}`;
    const known = newest.get(direction);
    if (!known || timeOf(link) > timeOf(known)) newest.set(direction, link);
  }
  return newest.values();
}

/**
 * One line for two radios. The map says only that they hear each other, or that
 * a route went between them over MQTT, so a guess is left out. The weaker
 * direction decides how the line looks.
 */
export function mergeLines(links: readonly SceneLink[]): SceneLink[] {
  const lines = new Map<string, SceneLink>();
  for (const link of newestLinks(links)) {
    const pair = pairOf(link);
    const known = lines.get(pair);
    if (
      !known ||
      (link.snr_db !== null &&
        (known.snr_db === null || link.snr_db < known.snr_db))
    )
      lines.set(pair, link);
  }
  return [...lines.values()];
}

export function resolveFreshness(
  value: SceneFreshness | undefined,
): SceneFreshness {
  return value === "fresh" || value === "stale" ? value : "unknown";
}
export function evidenceKind(evidence: string): EvidenceKind {
  const value = evidence.toLowerCase().replaceAll("_", " ");
  if (value.includes("gateway")) return "gateway";
  if (value.includes("neighbor")) return "neighbor";
  if (value.includes("traceroute") || value.includes("route hop"))
    return "route";
  if (value.includes("inferred")) return "inferred";
  if (value.includes("local") || value === "direct reception") return "local";
  return "other";
}

/** The map ends here. A place that is closer to a pole has nowhere to be drawn. */
export const MAX_LATITUDE = 85.05;

export function hasPosition(node: SceneNode): boolean {
  return (
    node.position !== null &&
    Number.isFinite(node.position.longitude) &&
    Number.isFinite(node.position.latitude) &&
    Math.abs(node.position.longitude) <= 180 &&
    Math.abs(node.position.latitude) <= 85.05112878
  );
}

function count(value: number, one: string, many: string): string {
  return `${value.toLocaleString()} ${value === 1 ? one : many}`;
}

export function prepareScene(scene: Scene, mode: RenderMode) {
  const index = new Map<string, SceneNode>();
  for (const node of scene.nodes.slice(0, nodeLimit))
    if (!index.has(node.id)) index.set(node.id, node);
  const seen = new Set<string>();
  const compatible: SceneLink[] = [];
  let incompatible = 0;
  let unresolved = 0;
  for (const link of scene.links) {
    if (seen.has(link.id)) continue;
    seen.add(link.id);
    const from = index.get(link.transmitter);
    const to = index.get(link.receiver);
    if (!from || !to || from.id === to.id) {
      unresolved += 1;
      continue;
    }
    if (from.protocol !== to.protocol) {
      incompatible += 1;
      continue;
    }
    compatible.push(link);
  }
  // The graph says who hears whom, and nobody heard a hop over MQTT.
  const eligible =
    mode === "map"
      ? compatible.filter(
          (link) =>
            // This page is about these connections, so no choice hides them.
            scene.focusedReporter ||
            isLinkTypeVisible(isMqttHop(link), scene.trafficVisibility),
        )
      : settledLinks(compatible).filter((link) => !isMqttHop(link));
  const connected = new Set(
    eligible.flatMap((link) => [link.transmitter, link.receiver]),
  );
  const nodes =
    mode === "map"
      ? spreadNodes([...index.values()].filter(hasPosition))
      : [...index.values()].filter(
          (node) =>
            connected.has(node.id) ||
            // Without any line there is nothing to stand beside.
            (connected.size > 0 && (node.own || node.id === scene.selected)),
        );
  if (mode === "map") for (const node of nodes) index.set(node.id, node);
  const renderable = new Set(nodes.map((node) => node.id));
  const drawable = (link: SceneLink): boolean =>
    renderable.has(link.transmitter) && renderable.has(link.receiver);
  let candidates = eligible;
  if (mode === "map") {
    const ordinary = new Map(
      mergeLines(eligible).map((link) => [pairOf(link), link]),
    );
    const requested = mergeLines(
      compatible.filter((link) => link.requestedNeighbor),
    );
    for (const link of requested) {
      const pair = pairOf(link);
      const current = ordinary.get(pair);
      if (!current || isMqttHop(current)) ordinary.set(pair, link);
      else
        ordinary.set(pair, {
          ...current,
          requestedNeighbor: true,
          observed_at: link.observed_at,
          freshness_seconds: link.freshness_seconds,
        });
    }
    candidates = [...ordinary.values()];
  }
  // The choices hide lines, and the legend says out of how many.
  const known =
    mode === "map" && eligible.length < compatible.length
      ? mergeLines(compatible)
      : candidates;
  const showsAll =
    scene.showAllLinks ??
    candidates.filter(drawable).length <=
      (mode === "map" ? automaticLineLimit : graphLineLimit);
  const isOpen = openLine(scene);
  // The ends decide, so the report that wins cannot change whose line it is.
  const ownerOf = ({ transmitter, receiver }: SceneLink): LineOwner =>
    index.get(transmitter)?.own || index.get(receiver)?.own
      ? "own"
      : transmitter === scene.selected || receiver === scene.selected
        ? "opened"
        : "other";
  /** The person's own lines first, because a limit cuts the end. */
  const own: DrawnLink[] = [];
  const near: DrawnLink[] = [];
  const rest: DrawnLink[] = [];
  let unplaced = 0;
  for (const link of candidates) {
    const owner = ownerOf(link);
    const isNear =
      owner === "opened" || Boolean(link.requestedNeighbor) || isOpen(link);
    if (!showsAll && !isNear && owner !== "own") continue;
    if (!drawable(link)) unplaced += 1;
    else
      (owner === "own" ? own : isNear ? near : rest).push({ ...link, owner });
  }
  const available = [own, near, rest].flatMap((group) =>
    group.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)),
  );
  const links = available.slice(0, edgeLimit);
  const missingPositions = [...index.values()].filter(
    (node) => !hasPosition(node),
  ).length;
  const isolated = index.size - connected.size;
  const hasOwn = scene.nodes.some((node) => node.own);
  const chosenLines = hasOwn
    ? " of your own radio and the one that you chose"
    : " of the radio or link that you chose";
  const messages = [
    `Showing ${links.length.toLocaleString()} of ${count(available.length, "line", "lines")}${showsAll ? "" : chosenLines}, at most ${edgeLimit.toLocaleString()} at a time.`,
  ];
  if (available.length > edgeLimit)
    messages.push("Filter the radios to see the other lines.");
  if (mode === "map" && missingPositions)
    messages.push(
      `${count(missingPositions, "radio has", "radios have")} no place on the map. The list shows every radio.`,
    );
  if (mode === "map" && unplaced)
    messages.push(
      `${count(unplaced, "link leads", "links lead")} to a radio that has no place on the map.`,
    );
  if (mode === "topology" && isolated)
    messages.push(
      `${count(isolated, "radio has", "radios have")} no known link. The list shows every radio.`,
    );
  if (incompatible)
    messages.push(
      `${count(incompatible, "link", "links")} between Meshtastic and MeshCore left out: these radios cannot hear each other.`,
    );
  if (unresolved)
    messages.push(
      `${count(unresolved, "link has", "links have")} no known radio at one end, and no line.`,
    );
  if (scene.nodes.length > nodeLimit)
    messages.push(
      `At most ${nodeLimit.toLocaleString()} radios are drawn. Filter the radios to see the others.`,
    );
  return {
    nodes,
    links,
    layoutLinks: eligible.slice(0, 50_000),
    index,
    missingPositions,
    isolated,
    /** Radios that this mode does not draw. */
    leftOut: index.size - nodes.length,
    incompatible,
    showsAll,
    drawableLinkCount: known.filter(drawable).length,
    hasOwn,
    message: messages.join(" "),
  };
}
export type PreparedScene = ReturnType<typeof prepareScene>;
