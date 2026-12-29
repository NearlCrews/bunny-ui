import type { Scene, SceneLink, SceneNode } from "./contracts";

export function rendererFixture(size = 5_000): Scene {
  const count = Math.max(0, Math.min(10_000, Math.floor(size)));
  const nodes: SceneNode[] = [];
  const groups = { meshtastic: [] as SceneNode[], meshcore: [] as SceneNode[] };
  for (let index = 0; index < count; index += 1) {
    const protocol = index % 3 === 0 ? "meshcore" : "meshtastic";
    const shared = index < Math.min(1_000, Math.floor(count / 5));
    const coordinate = index % 50;
    const node: SceneNode = {
      id: `renderer-${protocol}-${index.toString().padStart(5, "0")}`,
      name: `Synthetic ${protocol === "meshtastic" ? "Field" : "Ridge"} ${index + 1}`,
      protocol,
      watched: index % 997 === 0,
      freshness: index % 41 === 0 ? "stale" : "fresh",
      position:
        index >= count - Math.min(10, Math.floor(count / 100))
          ? null
          : {
              longitude: shared
                ? -86.5 + (coordinate % 10) * 0.04
                : -86 + (index % 100) * 0.015,
              latitude: shared
                ? 43 + Math.floor(coordinate / 10) * 0.04
                : 43 + Math.floor(index / 100) * 0.02,
              precision_m: index === 0 ? 1_000 : null,
              freshness: index % 41 === 0 ? "stale" : "fresh",
            },
    };
    nodes.push(node);
    groups[protocol].push(node);
  }
  const links: SceneLink[] = [];
  const evidence = [
    "local_reception",
    "reported_neighbor",
    "gateway_reported_reception",
    "traceroute_hop",
    "inferred",
  ];
  for (const [protocol, group] of Object.entries(groups)) {
    if (group.length < 2) continue;
    for (const [index, node] of group.entries())
      for (const offset of [1, 7]) {
        const receiver = group[(index + offset) % group.length];
        if (!receiver || receiver.id === node.id) continue;
        links.push({
          id: `renderer-link-${protocol}-${index}-${offset}`,
          transmitter: node.id,
          receiver: receiver.id,
          evidence: evidence[index % evidence.length] ?? "local_reception",
          snr_db: index % 11 === 0 ? null : (index % 19) - 9,
        });
      }
  }
  return { nodes, links, selected: nodes[0]?.id ?? null, showAllLinks: false };
}
