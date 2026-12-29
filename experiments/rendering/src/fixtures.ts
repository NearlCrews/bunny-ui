export type Protocol = "Meshtastic" | "MeshCore";
export type Evidence = "Local reception" | "Reported neighbor";

export interface FixtureNode {
  id: string;
  name: string;
  protocol: Protocol;
  longitude: number;
  latitude: number;
  x: number;
  y: number;
  watched: boolean;
}

export interface FixtureLink {
  id: string;
  transmitter: string;
  receiver: string;
  evidence: Evidence;
  snr: number;
  source: string;
  observedAt: string;
}

export const frozenAt = "2026-12-23T00:00:00Z";

export const nodes: FixtureNode[] = Array.from(
  { length: 5_000 },
  (_, index) => {
    const withinProtocol = index % 2_500;
    const coordinate = index < 1_000 ? index % 50 : index;
    const angle = (withinProtocol * 2.399963229728653) % (Math.PI * 2);
    const radius = Math.sqrt(withinProtocol / 2_500) * 9;
    return {
      id: `synthetic-${String(index + 1).padStart(4, "0")}`,
      name: `${index < 2_500 ? "Field" : "Ridge"} ${String(withinProtocol + 1).padStart(4, "0")}`,
      protocol: index < 2_500 ? "Meshtastic" : "MeshCore",
      longitude: (coordinate % 100) / 25 - 2,
      latitude: Math.floor(coordinate / 100) / 25 - 1,
      x: Math.cos(angle) * radius + (index < 2_500 ? -11 : 11),
      y: Math.sin(angle) * radius,
      watched: withinProtocol === 0,
    };
  },
);

export const nodeById = new Map(nodes.map((node) => [node.id, node]));

export const links: FixtureLink[] = nodes.flatMap((node, index) => {
  const groupStart = index < 2_500 ? 0 : 2_500;
  return [1, 17].map((offset) => {
    const receiver = nodes[groupStart + ((index + offset) % 2_500)];
    if (!receiver) throw new Error("Invalid synthetic link endpoint.");
    return {
      id: `${node.id}-${offset}`,
      transmitter: node.id,
      receiver: receiver.id,
      evidence:
        node.protocol === "Meshtastic" && offset === 17
          ? "Reported neighbor"
          : "Local reception",
      snr: ((index * 11 + offset) % 180) / 10 - 8,
      source:
        node.protocol === "Meshtastic"
          ? "Synthetic radio A"
          : "Synthetic companion B",
      observedAt: "2026-12-22T23:58:00Z",
    };
  });
});

export function linksFor(nodeId: string): FixtureLink[] {
  return links.filter(
    (link) => link.transmitter === nodeId || link.receiver === nodeId,
  );
}
