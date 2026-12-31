import { describe, expect, it } from "vitest";
import type { Scene, SceneLink, SceneNode } from "./contracts";
import { rendererFixture } from "./fixtures";
import { lineStrength } from "./link-signal";
import {
  formatMapLabel,
  labelTop,
  linkData,
  mapLabelLimit,
  placeMapLabels,
  pointData,
  precisionData,
  rankMapLabels,
  shortestArcBounds,
  shortestArcGeometry,
  stepAside,
} from "./map-data";
import {
  automaticLineLimit,
  edgeLimit,
  evidenceKind,
  graphLineLimit,
  markerState,
  mergeLines,
  openLine,
  prepareScene,
} from "./scene";

function node(
  id: string,
  protocol: SceneNode["protocol"],
  positioned = true,
): SceneNode {
  return {
    id,
    name: id,
    protocol,
    watched: false,
    position: positioned
      ? { longitude: id === "d" ? 1 : 0, latitude: 0, freshness: "fresh" }
      : null,
  };
}

describe("renderer evidence admission", () => {
  it("draws a line between two radios that report the same place", () => {
    const scene: Scene = {
      nodes: [node("a", "meshtastic"), node("b", "meshtastic")],
      links: [
        {
          id: "coincident",
          transmitter: "a",
          receiver: "b",
          evidence: "reported_neighbor",
          snr_db: 0,
        },
      ],
      selected: "a",
      showAllLinks: null,
    };
    const map = prepareScene(scene, "map");
    const drawn = scene.links.map((link) => ({ ...link, owner: "opened" }));
    expect(map.links).toEqual(drawn);
    const [a, b] = map.nodes.map((item) => item.position);
    expect(a).not.toEqual(b);
    expect(prepareScene(scene, "topology").links).toEqual(drawn);
    expect(scene.links[0]?.snr_db).toBe(0);
  });

  it("shows one state for each marker: own, needs a look, fresh, or old", () => {
    const icon = (extra: Partial<SceneNode>, selected = false) => {
      const scene: Scene = {
        nodes: [{ ...node("a", "meshcore"), ...extra }],
        links: [],
        selected: selected ? "a" : null,
        showAllLinks: null,
      };
      const prepared = prepareScene(scene, "map");
      return [false, true].flatMap((fixed) =>
        pointData(scene, prepared, fixed).features.map(
          (feature) =>
            `${fixed ? "pinned" : "free"} ${feature.properties?.icon}`,
        ),
      );
    };
    expect(icon({ freshness: "fresh" })).toEqual(["free meshcore-fresh-false"]);
    expect(icon({ freshness: "stale" })).toEqual(["free meshcore-old-false"]);
    expect(icon({ freshness: "unknown" })).toEqual(["free meshcore-old-false"]);
    expect(icon({ look: true, freshness: "fresh" })).toEqual([
      "pinned meshcore-look-false",
    ]);
    expect(icon({ own: true, look: true })).toEqual([
      "pinned meshcore-look-false",
    ]);
    expect(icon({ own: true })).toEqual(["pinned meshcore-own-false"]);
    expect(icon({ watched: true, freshness: "fresh" })).toEqual([
      "pinned meshcore-fresh-false",
    ]);
    expect(icon({ freshness: "fresh" }, true)).toEqual([
      "pinned meshcore-fresh-true",
    ]);
  });

  it("does not call a radio old because its position is old", () => {
    const current = node("a", "meshtastic");
    current.freshness = "fresh";
    current.position = { longitude: 11.1, latitude: 45.1, freshness: "stale" };
    expect(markerState(current)).toBe("fresh");
  });

  it("draws one line for two radios, as weak as the weaker direction, and no guess", () => {
    const link = (
      id: string,
      transmitter: string,
      receiver: string,
      snr_db: number | null,
      evidence = "local_reception",
    ) => ({ id, transmitter, receiver, evidence, snr_db });
    const lines = mergeLines([
      link("there", "a", "b", 6),
      link("back", "b", "a", -16),
      link("neighbor", "a", "b", null, "reported_neighbor"),
      link("unmeasured", "a", "c", null),
      link("measured", "c", "a", 2),
      link("guess", "b", "c", 9, "inferred"),
    ]);
    expect(lines.map(({ id }) => id)).toEqual(["back", "measured"]);
    expect([0, -0.1, -15, -15.1, null].map(lineStrength)).toEqual([
      "strong",
      "good",
      "good",
      "faint",
      "unknown",
    ]);
  });

  it("lets only the newest report of a direction decide how a line looks", () => {
    const report = (id: string, snr_db: number, observed_at: string) => ({
      id,
      transmitter: "a",
      receiver: "b",
      evidence: "local_reception",
      snr_db,
      observed_at,
    });
    const old = report("old", -18, "2026-12-26T01:00:00Z");
    const fresh = report("fresh", 5, "2026-12-26T12:00:00Z");
    for (const links of [
      [old, fresh],
      [fresh, old],
    ])
      expect(mergeLines(links).map(({ id }) => id)).toEqual(["fresh"]);
  });

  it("draws a hop over MQTT only between radios that do not hear each other", () => {
    const link = (
      id: string,
      transmitter: string,
      receiver: string,
      evidence = "traceroute_mqtt",
      observed_at = "2026-12-26T12:00:00Z",
    ) => ({ id, transmitter, receiver, evidence, snr_db: null, observed_at });
    const links = [
      link("there", "a", "b"),
      link("back", "b", "a"),
      link("old radio", "b", "a", "local_reception", "2026-12-20T12:00:00Z"),
      link("alone", "b", "d"),
      link("alone back", "d", "b"),
      link("guess", "a", "d", "inferred"),
    ];
    for (const order of [links, [...links].reverse()])
      expect(
        mergeLines(order)
          .map(({ transmitter, receiver }) => [transmitter, receiver].sort())
          .sort(),
      ).toEqual([
        ["a", "b"],
        ["b", "d"],
      ]);
    const scene: Scene = {
      nodes: ["a", "b", "d"].map((id) => node(id, "meshtastic")),
      links,
      selected: null,
      selectedLink: "there",
      showAllLinks: null,
    };
    const drawn = (shown: Scene) =>
      linkData(shown, prepareScene(shown, "map")).features.map(
        ({ properties }) => properties,
      );
    // To open the hop over MQTT marks the line that stands for both radios.
    expect(drawn(scene)).toEqual([
      {
        id: "old radio",
        owner: "other",
        strength: "unknown",
        traced: false,
        selected: true,
      },
      {
        id: "alone",
        owner: "other",
        strength: "mqtt",
        traced: true,
        selected: false,
      },
    ]);
  });

  it("lets the newest hop decide when no radio measured a signal", () => {
    const hop = (
      id: string,
      evidence: string,
      day: number,
      snr_db: number | null = null,
    ) => ({
      id,
      transmitter: "a",
      receiver: "b",
      evidence,
      snr_db,
      observed_at: `2026-12-${day}T12:00:00Z`,
    });
    const old = hop("old", "traceroute", 20);
    const mqtt = hop("mqtt", "traceroute_mqtt", 22);
    const later = hop("later", "traceroute", 24);
    const measured = hop("measured", "traceroute", 18, -4);
    const heard = hop("heard", "local_reception", 18);
    const drawn = (...links: Scene["links"]) => [
      mergeLines(links).map(({ id }) => id),
      mergeLines([...links].reverse()).map(({ id }) => id),
      prepareScene(
        {
          nodes: ["a", "b"].map((id) => node(id, "meshtastic")),
          links,
          selected: null,
          showAllLinks: true,
        },
        "topology",
      ).links.map(({ id }) => id),
    ];
    expect(drawn(old, mqtt)).toEqual([["mqtt"], ["mqtt"], []]);
    expect(drawn(old, mqtt, later)).toEqual([
      ["later"],
      ["later"],
      ["later", "old"],
    ]);
    // Proof that a radio heard the other one keeps the line, however old it is.
    expect(drawn(measured, mqtt)[0]).toEqual(["measured"]);
    expect(drawn(heard, mqtt)[0]).toEqual(["heard"]);
  });

  it("leaves a hop over MQTT out of the graph", () => {
    const graph = prepareScene(
      {
        nodes: ["a", "b", "c"].map((id) => node(id, "meshtastic")),
        links: [
          {
            id: "radio",
            transmitter: "a",
            receiver: "b",
            evidence: "traceroute",
            snr_db: 1,
          },
          {
            id: "mqtt",
            transmitter: "b",
            receiver: "c",
            evidence: "traceroute_mqtt",
            snr_db: null,
          },
        ],
        selected: null,
        showAllLinks: true,
      },
      "topology",
    );
    expect(graph.links.map(({ id }) => id)).toEqual(["radio"]);
    expect(graph.layoutLinks.map(({ id }) => id)).toEqual(["radio"]);
    expect(graph.nodes.map(({ id }) => id)).toEqual(["a", "b"]);
    expect(graph).toMatchObject({ isolated: 1, incompatible: 0 });
  });

  it("draws every line of a small map, and those of the selected radio otherwise", () => {
    const nodes = Array.from({ length: 28 }, (_, index) => ({
      ...node(`n${index}`, "meshtastic"),
      position: { longitude: index, latitude: 0 },
    }));
    const star = (count: number): Scene => ({
      nodes,
      links: Array.from({ length: count }, (_, index) => ({
        id: `l${index}`,
        transmitter: `n${index + 1}`,
        receiver: "n0",
        evidence: "local_reception",
        snr_db: 0,
      })),
      selected: null,
      showAllLinks: null,
    });
    expect(automaticLineLimit).toBe(25);
    expect(prepareScene(star(25), "map").links).toHaveLength(25);
    const many = prepareScene(star(26), "map");
    expect(many.links).toEqual([]);
    expect(
      prepareScene({ ...star(26), selected: "n3" }, "map").links,
    ).toHaveLength(1);
    expect(
      prepareScene({ ...star(26), showAllLinks: true }, "map").links,
    ).toHaveLength(26);
  });

  it("always draws whom the person's own radio hears", () => {
    const nodes = Array.from({ length: 30 }, (_, index) => ({
      ...node(`n${index}`, "meshtastic"),
      own: index === 0,
      position: { longitude: index, latitude: 0 },
    }));
    const links = nodes.slice(1).map(({ id }, index) => ({
      id: `l${index}`,
      transmitter: id,
      receiver: index < 4 ? "n0" : "n1",
      evidence: "reported_neighbor",
      snr_db: 0,
    }));
    const scene = { nodes, links, selected: null, showAllLinks: null };
    expect(prepareScene(scene, "map").links.map(({ id }) => id)).toEqual([
      "l0",
      "l1",
      "l2",
      "l3",
    ]);
    expect(
      prepareScene({ ...scene, selected: "n9" }, "map").links.map(
        ({ id }) => id,
      ),
    ).toEqual(["l0", "l1", "l2", "l3", "l8"]);
  });

  it("splits antimeridian links cleanly without world-spanning segments and includes link id properties", () => {
    const west = node("west", "meshtastic");
    west.position = { longitude: 179, latitude: 10, freshness: "fresh" };
    const east = node("east", "meshtastic");
    east.position = { longitude: -179, latitude: 14, freshness: "fresh" };
    const scene: Scene = {
      nodes: [west, east],
      links: [
        {
          id: "eastbound",
          transmitter: "west",
          receiver: "east",
          evidence: "local_reception",
          snr_db: 5,
          observed_at: "2026-12-29T00:00:00Z",
          freshness_seconds: 7_200,
        },
        {
          id: "westbound",
          transmitter: "east",
          receiver: "west",
          evidence: "reported_neighbor",
          snr_db: null,
        },
      ],
      selected: null,
      selectedLink: "westbound",
      linkReferenceTime: Date.parse("2026-12-29T01:30:00Z"),
      showAllLinks: true,
    };
    const prepared = prepareScene(scene, "map");
    expect(prepared.links.map(({ id }) => id)).toEqual(["eastbound"]);
    // Both directions, so that each side of the crossing is checked.
    const features = linkData(scene, {
      ...prepared,
      links: scene.links.map((link) => ({ ...link, owner: "other" as const })),
    }).features;
    expect(features).toHaveLength(2);
    const eastbound = features.find(
      (feature) => feature.properties?.id === "eastbound",
    );
    expect(eastbound?.properties).toEqual({
      id: "eastbound",
      owner: "other",
      strength: "strong",
      traced: false,
      selected: true,
      fadeAfter: -1_800,
      fadeSeconds: 3_600,
    });
    expect(eastbound?.geometry.type).toBe("MultiLineString");
    if (eastbound?.geometry.type === "MultiLineString") {
      expect(eastbound.geometry.coordinates).toHaveLength(2);
      const [first, second] = eastbound.geometry.coordinates;
      expect(first?.[0]).toEqual([179, 10]);
      expect(first?.[1]?.[0]).toBe(180);
      expect(second?.[0]?.[0]).toBe(-180);
      expect(second?.[1]).toEqual([-179, 14]);
      expect(first?.[1]?.[1]).toBeCloseTo(second?.[0]?.[1] ?? 0, 8);
      for (const segment of eastbound.geometry.coordinates) {
        const startLon = segment[0]?.[0] ?? 0;
        const endLon = segment[1]?.[0] ?? 0;
        expect(Math.abs(endLon - startLon)).toBeLessThanOrEqual(180);
        expect(startLon).toBeGreaterThanOrEqual(-180);
        expect(startLon).toBeLessThanOrEqual(180);
        expect(endLon).toBeGreaterThanOrEqual(-180);
        expect(endLon).toBeLessThanOrEqual(180);
      }
    }
    const westbound = features.find(
      (feature) => feature.properties?.id === "westbound",
    );
    expect(westbound?.properties).toEqual({
      id: "westbound",
      owner: "other",
      strength: "unknown",
      traced: false,
      selected: true,
    });
    expect(westbound?.geometry.type).toBe("MultiLineString");
    if (westbound?.geometry.type === "MultiLineString") {
      const [first, second] = westbound.geometry.coordinates;
      expect(first?.[0]).toEqual([-179, 14]);
      expect(first?.[1]?.[0]).toBe(-180);
      expect(second?.[0]?.[0]).toBe(180);
      expect(second?.[1]).toEqual([179, 10]);
    }
    const meridianTouch = shortestArcGeometry(
      { longitude: 179, latitude: 5 },
      { longitude: -180, latitude: 6 },
    );
    expect(meridianTouch).toEqual({
      type: "LineString",
      coordinates: [
        [179, 5],
        [180, 6],
      ],
    });
    const sameMeridian = shortestArcGeometry(
      { longitude: 180, latitude: 5 },
      { longitude: -180, latitude: 15 },
    );
    expect(sameMeridian).toEqual({
      type: "LineString",
      coordinates: [
        [180, 5],
        [180, 15],
      ],
    });
  });

  it("frames antimeridian pairs and widely distributed points along the shortest arc", () => {
    const pair = shortestArcBounds([
      { longitude: 179, latitude: 10 },
      { longitude: -179, latitude: 12 },
    ]);
    expect(pair).toEqual([
      [179, 10],
      [181, 12],
    ]);
    const shifted = shortestArcBounds([
      { longitude: 179.5, latitude: -16 },
      { longitude: -178.5, latitude: -15 },
    ]);
    expect(shifted).toEqual([
      [-180.5, -16],
      [-178.5, -15],
    ]);
    const symmetricGlobal = shortestArcBounds([
      { longitude: -170, latitude: 0 },
      { longitude: -80, latitude: 10 },
      { longitude: 10, latitude: -10 },
      { longitude: 100, latitude: 20 },
    ]);
    expect(symmetricGlobal).toEqual([
      [-170, -10],
      [100, 20],
    ]);
    const asymmetricGlobal = shortestArcBounds([
      { longitude: -160, latitude: 0 },
      { longitude: 0, latitude: 10 },
      { longitude: 170, latitude: -10 },
    ]);
    expect(asymmetricGlobal).toEqual([
      [-190, -10],
      [0, 10],
    ]);
  });

  it("names the selected radio first, then own, needing a look, watched, and the most recent", () => {
    const nodes: SceneNode[] = Array.from({ length: 40 }, (_, index) => ({
      id: `node-${String(index).padStart(2, "0")}`,
      name:
        index === 35
          ? "<script>alert(1)</script> Long Selected Node Name Beyond Limit"
          : `Node ${index}`,
      protocol: "meshtastic",
      watched: index === 10 || index === 20,
      own: index === 30,
      look: index === 25,
      lastHeard: index === 7 ? 900 : 100,
      freshness: index % 2 === 0 ? "fresh" : "stale",
      position: {
        longitude: -86 + index * 0.1,
        latitude: 43,
        freshness: "fresh",
      },
    }));
    const scene: Scene = {
      nodes,
      links: [],
      selected: "node-35",
      showAllLinks: null,
    };
    const prepared = prepareScene(scene, "map");
    const ranked = rankMapLabels(scene, prepared);
    expect(ranked[0]?.id).toBe("node-35");
    expect(ranked[0]?.selected).toBe(true);
    expect(ranked.slice(1, 7).map(({ id }) => id)).toEqual([
      "node-30",
      "node-25",
      "node-10",
      "node-20",
      "node-07",
      "node-00",
    ]);
    expect(formatMapLabel(nodes[35] ?? node("x", "meshtastic"))).toBe(
      "<script>alert(1)</script> Long …",
    );
    const placed = placeMapLabels(
      ranked,
      (lon) => ({ x: (lon + 86) * 2500 + 100, y: 200 }),
      { width: 20_000, height: 600 },
    );
    expect(placed.length).toBeLessThanOrEqual(mapLabelLimit);
    expect(placed[0]?.id).toBe("node-35");
    const colliding = placeMapLabels(
      ranked,
      () => ({ x: 200, y: 200 }),
      { width: 800, height: 600 },
      [{ left: 100, right: 300, top: 100, bottom: 250 }],
    );
    expect(colliding.map((item) => item.id)).toEqual(["node-35"]);
    const obstructed = placeMapLabels(
      ranked.slice(1, 4),
      () => ({ x: 200, y: 200 }),
      { width: 800, height: 600, padding: { left: 200 } },
    );
    expect(obstructed).toEqual([]);
  });

  it("draws every link of a small graph, and those of the selection in a larger one", () => {
    const graph = (count: number): Scene => ({
      nodes: [node("a", "meshtastic"), node("d", "meshtastic")],
      links: Array.from({ length: count }, (_, index) => ({
        id: `l${index}`,
        transmitter: "a",
        receiver: "d",
        evidence: "local_reception",
        snr_db: 2,
      })),
      selected: null,
      showAllLinks: null,
    });
    const small = graph(graphLineLimit);
    expect(prepareScene(small, "topology").links).toHaveLength(500);
    const large = graph(graphLineLimit + 1);
    const hidden = prepareScene(large, "topology");
    expect(hidden.links).toEqual([]);
    expect(hidden).toMatchObject({
      showsAll: false,
      drawableLinkCount: 501,
    });
    expect(hidden.message).toContain(
      "Showing 0 of 0 lines of the radio or link that you chose, at most",
    );
    const shown = prepareScene({ ...large, showAllLinks: true }, "topology");
    expect(shown.links).toHaveLength(501);
    const chosen = prepareScene({ ...large, selected: "a" }, "topology");
    expect(chosen.links).toHaveLength(501);
  });
  it("does not invent positions, cross-protocol links, duplicate edges, or reverse evidence", () => {
    const scene: Scene = {
      nodes: [
        node("a", "meshtastic"),
        node("b", "meshtastic", false),
        node("c", "meshcore"),
        node("d", "meshtastic"),
      ],
      links: [
        {
          id: "direct",
          transmitter: "a",
          receiver: "d",
          evidence: "local_reception",
          snr_db: 0,
        },
        {
          id: "missing-position",
          transmitter: "a",
          receiver: "b",
          evidence: "reported_neighbor",
          snr_db: null,
        },
        {
          id: "incompatible",
          transmitter: "a",
          receiver: "c",
          evidence: "inferred",
          snr_db: null,
        },
        {
          id: "direct",
          transmitter: "a",
          receiver: "d",
          evidence: "local_reception",
          snr_db: 0,
        },
      ],
      selected: "a",
      showAllLinks: true,
    };
    const map = prepareScene(scene, "map");
    expect(map.nodes.map(({ id }) => id)).toEqual(["a", "c", "d"]);
    expect(map.links).toEqual([{ ...scene.links[0], owner: "opened" }]);
    expect(map.links[0]?.snr_db).toBe(0);
    expect(map.incompatible).toBe(1);
    expect(map.missingPositions).toBe(1);
    const topology = prepareScene(scene, "topology");
    expect(topology.nodes.map(({ id }) => id)).toEqual(["a", "b", "d"]);
    expect(topology.links).toHaveLength(2);
    expect(topology.links.some((link) => link.transmitter === "d")).toBe(false);
  });

  it("draws the own and the selected radio without a line, but never alone", () => {
    const radio = (id: string, own = false): Scene["nodes"][number] => ({
      id,
      name: id,
      protocol: "meshtastic",
      watched: false,
      own,
      position: null,
    });
    const scene: Scene = {
      nodes: ["a", "b", "c", "d"]
        .map((id) => radio(id))
        .concat(radio("o", true)),
      links: [
        {
          id: "direct",
          transmitter: "a",
          receiver: "b",
          evidence: "neighbor_report",
          snr_db: null,
        },
      ],
      selected: "c",
      showAllLinks: null,
    };
    const some = prepareScene(scene, "topology");
    expect(some.nodes.map(({ id }) => id)).toEqual(["a", "b", "c", "o"]);
    expect(some.leftOut).toBe(1);
    const none = prepareScene({ ...scene, links: [] }, "topology");
    expect(none.nodes).toEqual([]);
    expect(none.leftOut).toBe(5);
  });

  it("keeps watched and selected identities out of clustering and preserves zero coordinates", () => {
    const scene = rendererFixture(100);
    scene.selected = scene.nodes[2]?.id ?? null;
    const first = scene.nodes[0];
    if (first)
      first.position = { longitude: 0, latitude: 0, precision_m: 1_000 };
    const prepared = prepareScene(scene, "map");
    const fixed = pointData(scene, prepared, true);
    const clustered = pointData(scene, prepared, false);
    expect(fixed.features.map((feature) => feature.id)).toContain(
      scene.selected,
    );
    expect(fixed.features.map((feature) => feature.id)).toContain(first?.id);
    expect(
      clustered.features.some(
        (feature) => feature.id === scene.selected || feature.id === first?.id,
      ),
    ).toBe(false);
    scene.selected = first?.id ?? null;
    expect(
      precisionData(scene).features[0]?.geometry.coordinates[0],
    ).toHaveLength(65);
    expect(
      fixed.features.find((feature) => feature.id === first?.id)?.geometry
        .coordinates,
    ).toEqual([0, 0]);
  });

  it("caps a deterministic scale scene without changing the supplied evidence", () => {
    const scene = rendererFixture();
    expect(scene).toEqual(rendererFixture());
    expect(scene.nodes).toHaveLength(5_000);
    expect(scene.links).toHaveLength(10_000);
    const shared = scene.nodes
      .slice(0, 1_000)
      .map(
        (entry) => `${entry.position?.longitude}:${entry.position?.latitude}`,
      );
    expect(new Set(shared).size).toBe(50);
    expect(new Set(scene.links.map((link) => link.id)).size).toBe(10_000);
    const selected = prepareScene(scene, "topology");
    expect(selected.links).toHaveLength(4);
    scene.showAllLinks = true;
    const all = prepareScene(scene, "topology");
    expect(all.links).toHaveLength(edgeLimit);
    expect(all.message).toContain("Filter the radios to see the other lines.");
    const reversed = prepareScene(
      { ...scene, links: [...scene.links].reverse() },
      "topology",
    );
    expect(reversed.links).toEqual(all.links);
    expect(scene.links).toHaveLength(10_000);
  });

  it("draws supplied quantized bounds without turning them into a metric radius", () => {
    const scene = rendererFixture(1);
    const node = scene.nodes[0];
    if (!node) throw new Error("Missing fixture node");
    node.position = {
      longitude: 179.99,
      latitude: 40,
      precision_m: 1000,
      precision_bounds: { west: 179.98, east: 180, south: 39.99, north: 40.01 },
    };
    scene.selected = node.id;
    expect(precisionData(scene).features[0]?.geometry.coordinates).toEqual([
      [
        [179.98, 39.99],
        [180, 39.99],
        [180, 40.01],
        [179.98, 40.01],
        [179.98, 39.99],
      ],
    ]);
    if (!node.position.precision_bounds)
      throw new Error("Missing fixture bounds");
    node.position.precision_bounds.west = Number.NaN;
    expect(precisionData(scene).features).toEqual([]);
  });

  it("keeps reported, measured, routed, inferred, and unknown evidence distinct", () => {
    expect(
      [
        "local_reception",
        "gateway_reported_reception",
        "reported_neighbor",
        "traceroute_hop",
        "inferred",
        "unrecognized",
      ].map(evidenceKind),
    ).toEqual(["local", "gateway", "neighbor", "route", "inferred", "other"]);
  });
});

describe("lines and names beside groups", () => {
  const link = (id: string, transmitter: string, receiver: string) => ({
    id,
    transmitter,
    receiver,
    evidence: "reported_neighbor",
    snr_db: 0,
  });
  const at = (id: string, longitude: number): SceneNode => ({
    ...node(id, "meshtastic"),
    position: { longitude, latitude: 0, freshness: "fresh" },
  });
  const scene: Scene = {
    nodes: [at("a", 0), at("b", 1), at("c", 2)],
    links: [link("a-b", "a", "b"), link("b-c", "b", "c")],
    selected: null,
    selectedLink: null,
    showAllLinks: true,
  };

  it("ends a line at the group that holds its radio, and draws none inside a group", () => {
    const group = { longitude: 0.5, latitude: 0 };
    const lines = linkData(
      scene,
      prepareScene(scene, "map"),
      new Map([
        ["a", group],
        ["b", group],
      ]),
    ).features;
    expect(lines.map(({ id, geometry }) => [id, geometry])).toEqual([
      [
        "b-c",
        {
          type: "LineString",
          coordinates: [
            [0.5, 0],
            [2, 0],
          ],
        },
      ],
    ]);
  });

  it("marks the open connection in both directions, and no other", () => {
    const open = { ...scene, selectedLink: "a-b" };
    const isOpen = openLine(open);
    expect(isOpen(link("a-b", "a", "b"))).toBe(true);
    expect(isOpen(link("b-a", "b", "a"))).toBe(true);
    expect(isOpen(link("b-c", "b", "c"))).toBe(false);
    expect(openLine(scene)(link("a-b", "a", "b"))).toBe(false);
    expect(
      linkData(open, prepareScene(open, "map")).features.map(
        ({ properties }) => [properties?.id, properties?.selected],
      ),
    ).toEqual([
      ["a-b", true],
      ["b-c", false],
    ]);
  });

  it("moves a group just far enough from a marker that must stay visible", () => {
    const mark = { x: 100, y: 100 };
    expect(stepAside(mark, 30, [])).toEqual([0, 0]);
    expect(stepAside(mark, 30, [{ x: 130, y: 100 }])).toEqual([0, 0]);
    expect(stepAside(mark, 30, [{ x: 110, y: 100 }])).toEqual([-20, 0]);
    expect(stepAside(mark, 30, [mark])).toEqual([0, -30]);
  });

  it("puts a name above its marker at the lower edge, and leaves it out without room", () => {
    const current = { ...scene, nodes: [at("low", 0)], links: [] };
    const place = (y: number, height: number) =>
      placeMapLabels(
        rankMapLabels(current, prepareScene(current, "map")),
        () => ({ x: 200, y }),
        { width: 400, height },
      ).map((name) => labelTop(name));
    expect(place(200, 400)).toEqual([14]);
    expect(place(390, 400)).toEqual([-38]);
    expect(place(30, 60)).toEqual([]);
  });

  it("never lets a name cover a marker that must stay visible", () => {
    const own = { ...at("own", 0), own: true };
    // The name below this marker would lie over the own one.
    const above = {
      ...node("above", "meshtastic"),
      position: { longitude: 0, latitude: 20, freshness: "fresh" as const },
    };
    const names = (nodes: SceneNode[]) => {
      const current = { ...scene, nodes, links: [] };
      return placeMapLabels(
        rankMapLabels(current, prepareScene(current, "map")),
        (longitude, latitude) => ({ x: 200 + longitude, y: 200 - latitude }),
        { width: 400, height: 400 },
      ).map(({ id, above = false }) => [id, above]);
    };
    expect(names([own, above])).toEqual([
      ["own", false],
      ["above", true],
    ]);
    expect(names([above])).toEqual([["above", false]]);
  });
});

describe("geographic map traffic visibility", () => {
  const at = (id: string, longitude: number): SceneNode => ({
    ...node(id, "meshtastic"),
    position: { longitude, latitude: 0, freshness: "fresh" },
  });
  const baseScene: Scene = {
    nodes: [at("a", 0), at("b", 1), at("c", 2), at("d", 3)],
    links: [
      {
        id: "ab-radio",
        transmitter: "a",
        receiver: "b",
        evidence: "local_reception",
        snr_db: 4,
        observed_at: "2026-12-26T10:00:00Z",
      },
      {
        id: "ab-mqtt",
        transmitter: "a",
        receiver: "b",
        evidence: "traceroute_mqtt",
        snr_db: null,
        observed_at: "2026-12-26T12:00:00Z",
      },
      {
        id: "bc-mqtt",
        transmitter: "b",
        receiver: "c",
        evidence: "traceroute_mqtt",
        snr_db: null,
        observed_at: "2026-12-26T12:00:00Z",
      },
      {
        id: "cd-unknown-radio",
        transmitter: "c",
        receiver: "d",
        evidence: "traceroute",
        snr_db: null,
        observed_at: "2026-12-26T11:00:00Z",
      },
    ],
    selected: "a",
    showAllLinks: true,
  };

  it("respects RF preference when both are enabled and retains unmeasured radio uncertainty", () => {
    const shown = {
      ...baseScene,
      trafficVisibility: { radio: true, mqtt: true },
    };
    const features = linkData(shown, prepareScene(shown, "map")).features.map(
      ({ properties }) => [properties?.id, properties?.strength],
    );
    expect(features).toEqual([
      ["ab-radio", "strong"],
      ["bc-mqtt", "mqtt"],
      ["cd-unknown-radio", "unknown"],
    ]);
  });

  it("shows only radio lines when MQTT is off, retaining unmeasured radio evidence", () => {
    const shown = {
      ...baseScene,
      trafficVisibility: { radio: true, mqtt: false },
    };
    const features = linkData(shown, prepareScene(shown, "map")).features.map(
      ({ properties }) => [properties?.id, properties?.strength],
    );
    expect(features).toEqual([
      ["ab-radio", "strong"],
      ["cd-unknown-radio", "unknown"],
    ]);
  });

  it("filters before pair merge so MQTT-only reveals known MQTT evidence on mixed pairs", () => {
    const shown = {
      ...baseScene,
      trafficVisibility: { radio: false, mqtt: true },
    };
    const features = linkData(shown, prepareScene(shown, "map")).features.map(
      ({ properties }) => [properties?.id, properties?.strength],
    );
    expect(features).toEqual([
      ["ab-mqtt", "mqtt"],
      ["bc-mqtt", "mqtt"],
    ]);
  });

  it("hides all lines when both are off while keeping all radio markers and selection", () => {
    const shown = {
      ...baseScene,
      trafficVisibility: { radio: false, mqtt: false },
    };
    const prepared = prepareScene(shown, "map");
    expect(prepared.links).toEqual([]);
    expect(prepared.nodes.map(({ id }) => id)).toEqual(["a", "b", "c", "d"]);
    expect(shown.selected).toBe("a");
  });

  it("hides no line of a page that shows what one radio reported", () => {
    const shown = {
      ...baseScene,
      focusedReporter: "a",
      trafficVisibility: { radio: false, mqtt: false },
    };
    expect(prepareScene(shown, "map").links.map(({ id }) => id)).toEqual(
      prepareScene(baseScene, "map").links.map(({ id }) => id),
    );
  });

  it("counts each known pair once, also when a switch hides its line", () => {
    const count = (trafficVisibility: Scene["trafficVisibility"]) =>
      prepareScene({ ...baseScene, trafficVisibility }, "map")
        .drawableLinkCount;
    const known = count({ radio: true, mqtt: true });
    expect(known).toBeGreaterThan(0);
    expect(count({ radio: true, mqtt: false })).toBe(known);
    expect(count({ radio: false, mqtt: true })).toBe(known);
    expect(count({ radio: false, mqtt: false })).toBe(known);
  });

  it("does not alter topology mode when trafficVisibility is set", () => {
    const shown = {
      ...baseScene,
      trafficVisibility: { radio: false, mqtt: false },
    };
    const topology = prepareScene(shown, "topology");
    expect(topology.links.map(({ id }) => id)).toEqual([
      "ab-radio",
      "cd-unknown-radio",
    ]);
  });
});

describe("whose line it is", () => {
  const radio = (id: string, own = false): SceneNode => ({
    ...node(id, "meshtastic"),
    own,
    position: { longitude: id.charCodeAt(0) - 97, latitude: 0 },
  });
  const line = (
    transmitter: string,
    receiver: string,
    extra: Partial<SceneLink> = {},
  ): SceneLink => ({
    id: `${transmitter}-${receiver}`,
    transmitter,
    receiver,
    evidence: "local_reception",
    snr_db: 0,
    ...extra,
  });
  const mesh = (extra: Partial<Scene> = {}): Scene => ({
    nodes: [radio("a", true), radio("b", true), radio("c"), radio("d")],
    links: [
      line("a", "b"),
      line("a", "c"),
      line("d", "b", { evidence: "reported_neighbor" }),
      line("c", "d"),
    ],
    selected: null,
    showAllLinks: true,
    ...extra,
  });
  const owners = (scene: Scene, mode: "map" | "topology" = "map") =>
    Object.fromEntries(
      prepareScene(scene, mode).links.map(({ id, owner }) => [id, owner]),
    );

  it("is own with an own radio at one end or both, whoever reported it", () => {
    const expected = { "a-b": "own", "a-c": "own", "d-b": "own" };
    expect(owners(mesh())).toEqual({ ...expected, "c-d": "other" });
    expect(owners(mesh(), "topology")).toEqual({
      ...expected,
      "c-d": "other",
    });
  });

  it("is own for a hop over MQTT too", () => {
    const evidence = "traceroute_mqtt";
    expect(
      owners(
        mesh({
          links: [line("c", "a", { evidence }), line("c", "d", { evidence })],
        }),
      ),
    ).toEqual({ "c-a": "own", "c-d": "other" });
  });

  it("is never own without an own radio", () => {
    const nodes = ["a", "b", "c", "d"].map((id) => radio(id));
    const prepared = prepareScene(mesh({ nodes, selected: "c" }), "map");
    expect(prepared.hasOwn).toBe(false);
    expect(prepareScene(mesh(), "map").hasOwn).toBe(true);
    expect(owners(mesh({ nodes, selected: "c" }))).toEqual({
      "a-c": "opened",
      "c-d": "opened",
      "a-b": "other",
      "d-b": "other",
    });
  });

  it("does not change when another report of the same two radios wins", () => {
    for (const [first, second] of [
      ["local_reception", "reported_neighbor"],
      ["reported_neighbor", "traceroute"],
      ["traceroute", "local_reception"],
    ] as const)
      for (const [far, owner] of [
        ["a", "own"],
        ["d", "other"],
      ] as const) {
        const links = [
          line("c", far, {
            id: "one",
            evidence: first,
            observed_at: "2026-12-29T10:00:00Z",
          }),
          line("c", far, {
            id: "two",
            evidence: second,
            observed_at: "2026-12-29T11:00:00Z",
          }),
        ];
        expect(owners(mesh({ links }))).toEqual({ two: owner });
      }
  });

  it("is opened only for lines of the opened radio that are not own", () => {
    for (const mode of ["map", "topology"] as const) {
      expect(owners(mesh({ selected: "c" }), mode)).toEqual({
        "a-b": "own",
        "a-c": "own",
        "d-b": "own",
        "c-d": "opened",
      });
      // Opening an own radio recolors nothing.
      expect(owners(mesh({ selected: "a" }), mode)).toEqual(
        owners(mesh(), mode),
      );
    }
  });

  it("keeps the opened radio's lines while one of them is selected", () => {
    const selected = mesh({
      selected: "c",
      selectedLink: "c-d",
      showAllLinks: false,
      links: [line("c", "d"), line("c", "e"), line("d", "e")],
      nodes: ["c", "d", "e"].map((id) => radio(id)),
    });
    expect(owners(selected)).toEqual({ "c-d": "opened", "c-e": "opened" });
    // A line that was opened from a link is judged by its ends alone.
    expect(owners({ ...selected, selected: null })).toEqual({ "c-d": "other" });
  });
});

describe("all known connections", () => {
  /** Lines between radios of others, and one line of the own radio. */
  const mesh = (others: number, showAllLinks: boolean | null): Scene => ({
    nodes: Array.from({ length: others + 2 }, (_, index) => ({
      ...node(`n${index}`, "meshtastic"),
      own: index === 0,
      position: { longitude: (index % 1_000) / 10, latitude: index / 1_000 },
    })),
    links: Array.from({ length: others + 1 }, (_, index) => ({
      id: `l${index}`,
      transmitter: `n${index}`,
      receiver: `n${index + 1}`,
      evidence: "local_reception",
      snr_db: 0,
    })),
    selected: null,
    showAllLinks,
  });

  it.each([
    ["map", automaticLineLimit],
    ["topology", graphLineLimit],
  ] as const)(
    "on the %s, the size decides at %i lines until a person chooses",
    (mode, limit) => {
      const shown = (lines: number, choice: boolean | null) => {
        const { links, showsAll, drawableLinkCount } = prepareScene(
          mesh(lines - 1, choice),
          mode,
        );
        // The legend says how many of all these lines are drawn.
        expect(drawableLinkCount).toBe(lines);
        return [links.length, showsAll];
      };
      expect(shown(limit, null)).toEqual([limit, true]);
      expect(shown(limit + 1, null)).toEqual([1, false]);
      expect(shown(limit, false)).toEqual([1, false]);
      expect(shown(limit + 1, false)).toEqual([1, false]);
      expect(shown(limit, true)).toEqual([limit, true]);
      expect(shown(limit + 1, true)).toEqual([limit + 1, true]);
    },
  );

  it.each(["map", "topology"] as const)(
    "draws a report that the person asked for on the %s while they are off",
    (mode) => {
      const scene = mesh(5, false);
      scene.links = scene.links.map((link) => ({
        ...link,
        requestedNeighbor: link.id === "l3",
      }));
      expect(prepareScene(scene, mode).links.map(({ id }) => id)).toEqual([
        "l0",
        "l3",
      ]);
    },
  );

  it.each(["map", "topology"] as const)(
    "keeps own lines, then near ones, at the drawing limit of the %s",
    (mode) => {
      const scene = mesh(edgeLimit + 100, true);
      const last = scene.nodes.at(-1);
      const first = scene.nodes[0];
      if (!first || !last) throw new Error("Missing fixture node");
      // The own radio has the last line in the order of the IDs.
      first.own = false;
      last.own = true;
      scene.links = scene.links.map((link, index) => ({
        ...link,
        id: `l${String(index).padStart(5, "0")}`,
        requestedNeighbor: index === edgeLimit + 20,
      }));
      scene.selected = `n${edgeLimit + 50}`;
      scene.selectedLink = `l0${edgeLimit + 30}`;
      const { links, drawableLinkCount, message } = prepareScene(scene, mode);
      expect(links).toHaveLength(edgeLimit);
      expect(drawableLinkCount).toBe(edgeLimit + 101);
      expect(message).toContain("Showing 5,000 of 5,101 lines, at most");
      expect(links.slice(0, 6).map(({ id, owner }) => [id, owner])).toEqual([
        ["l05100", "own"],
        ["l05020", "other"],
        ["l05030", "other"],
        ["l05049", "opened"],
        ["l05050", "opened"],
        ["l00000", "other"],
      ]);
    },
  );
});
