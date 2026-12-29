import type {
  Snapshot,
  Traffic,
  Workspace,
  WorkspaceLink,
  WorkspaceNode,
} from "../../contracts/foundation-client/types.gen";

/** Synthetic results for page routes. Every name and place is made up. */
export function makeNode(
  index: number,
  overrides: Partial<WorkspaceNode> = {},
): WorkspaceNode {
  const id = `node-${String(index).padStart(2, "0")}`;
  return {
    id,
    name: `Synthetic Node ${String(index).padStart(2, "0")}`,
    protocol: index % 2 === 0 ? "meshcore" : "meshtastic",
    network_id: "synthetic-net",
    source_id: "src-1",
    watched: false,
    context_only: false,
    last_heard: "2026-12-24T11:45:00Z",
    freshness: "fresh",
    position: null,
    position_history: [],
    ...overrides,
  };
}

export function makePacket(
  index: number,
  overrides: Partial<Traffic> = {},
): Traffic {
  const id = `pkt-${String(index).padStart(2, "0")}`;
  return {
    id,
    protocol: "meshtastic",
    network_id: "synthetic-net",
    sender: "node-01",
    destination: "node-02",
    packet_id: 100 + index,
    packet_type: "neighbor_info",
    received_at: `2026-12-24T11:${String(59 - (index % 50)).padStart(2, "0")}:00Z`,
    counts_as_traffic: true,
    reception_count: 1,
    observation_count: 1,
    excluded_observation_count: 0,
    receptions_truncated: false,
    provenance: "Synthetic browser regression",
    receptions: [
      {
        id: `rx-${id}`,
        source_id: "src-1",
        receiver: "node-02",
        received_at: `2026-12-24T11:${String(59 - (index % 50)).padStart(2, "0")}:00Z`,
        connection: "serial",
        ingest_class: "live",
        decode_state: "decoded_by_radio",
        authenticity: "plaintext",
        via_mqtt: false,
        rssi_dbm: -92,
        snr_db: 6.5,
        evidence: "local_reception",
        counts_as_traffic: true,
      },
    ],
    ...overrides,
  };
}

export function makeLink(
  index: number,
  overrides: Partial<WorkspaceLink> = {},
): WorkspaceLink {
  return {
    id: `link-${String(index).padStart(2, "0")}`,
    transmitter: "node-01",
    receiver: "node-02",
    reporter: "node-02",
    source_id: "src-1",
    evidence: "local_reception",
    snr_db: 7.5,
    observed_at: "2026-12-24T11:40:00Z",
    sample_count: 1,
    known_signal_samples: 1,
    freshness: "fresh",
    provenance: "Direct reception",
    possibly_cached_repeats: 0,
    freshness_seconds: 7200,
    ...overrides,
  };
}

export function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  const nodes = overrides.nodes ?? [makeNode(1), makeNode(2)];
  const links = overrides.links ?? [makeLink(1)];
  const traffic = overrides.traffic ?? [makePacket(1)];
  const sources = overrides.sources ?? [
    {
      id: "src-1",
      name: "Primary Radio",
      protocol: "meshtastic",
      state: "connected",
      capabilities: ["observe"],
      connection: "serial",
    },
  ];
  return {
    cursor: "epoch:10",
    occurred_at: "2026-12-24T12:00:00Z",
    fixture: false,
    reference_time: "2026-12-24T12:00:00Z",
    range: {
      since: "2026-12-23T12:00:00Z",
      until: "2026-12-24T12:00:00Z",
    },
    default_range: {
      since: "2026-12-23T12:00:00Z",
      until: "2026-12-24T12:00:00Z",
    },
    filters: {},
    options: {
      protocols: ["meshtastic", "meshcore"],
      networks: ["synthetic-net"],
      sources: sources.map(({ id, name }) => ({ id, name })),
      connections: ["serial", "mqtt"],
      evidence_types: ["local_reception", "reported_neighbor"],
    },
    nodes,
    sources,
    links,
    traffic,
    statistics: {
      nodes: nodes.length,
      positioned_nodes: nodes.filter((node) => node.position !== null).length,
      logical_packets: traffic.length,
      receptions: traffic.reduce((sum, item) => sum + item.reception_count, 0),
      excluded_observations: 0,
      link_samples: links.reduce((sum, item) => sum + item.sample_count, 0),
      sources: sources.length,
    },
    timeline: [
      {
        since: "2026-12-24T10:00:00Z",
        until: "2026-12-24T11:00:00Z",
        logical_packets: 0,
        receptions: 0,
        excluded_observations: 0,
      },
      {
        since: "2026-12-24T11:00:00Z",
        until: "2026-12-24T12:00:00Z",
        logical_packets: traffic.length,
        receptions: traffic.reduce(
          (sum, item) => sum + item.reception_count,
          0,
        ),
        excluded_observations: 0,
      },
    ],
    top_senders: [
      ...new Set(traffic.flatMap(({ sender }) => sender || [])),
    ].map((sender) => ({
      sender,
      logical_packets: traffic.filter((item) => item.sender === sender).length,
    })),
    coverage: [
      {
        source_id: sources[0]?.id ?? "src-1",
        since: "2026-12-24T10:00:00Z",
        until: "2026-12-24T11:00:00Z",
        state: "gap",
        note: "Synthetic coverage gap",
      },
      {
        source_id: sources[0]?.id ?? "src-1",
        since: "2026-12-24T11:00:00Z",
        until: "2026-12-24T12:00:00Z",
        state: "connected",
        note: "Synthetic active coverage",
      },
    ],
    bounds: {
      node_limit: 5000,
      link_limit: 10000,
      traffic_limit: 200,
      total_nodes: nodes.length,
      total_links: links.length,
      total_traffic: traffic.length,
      nodes_truncated: false,
      links_truncated: false,
      traffic_truncated: false,
    },
    limitations: [],
    freshness_thresholds: {
      node_seconds: 7200,
      position_seconds: 7200,
      reported_neighbor_seconds: 46800,
      traceroute_seconds: 86400,
      local_reception_seconds: 7200,
    },
    ...overrides,
  };
}

export function makeSnapshot(sources: Snapshot["sources"]): Snapshot {
  return {
    cursor: "epoch:10",
    occurred_at: "2026-12-24T12:00:00Z",
    fixture: false,
    nodes: [],
    links: [],
    sources,
  };
}
