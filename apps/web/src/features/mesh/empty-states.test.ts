import { describe, expect, it } from "vitest";
import type { Snapshot } from "../../shared/types";
import { evaluateWorkspaceEmptyStates } from "./empty-states";
import type { Traffic, Workspace } from "./types";

function baseWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return {
    cursor: "epoch:1",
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
      protocols: [],
      networks: [],
      sources: [],
      connections: [],
      evidence_types: [],
    },
    nodes: [],
    sources: [],
    links: [],
    traffic: [],
    statistics: {
      nodes: 0,
      positioned_nodes: 0,
      logical_packets: 0,
      receptions: 0,
      excluded_observations: 0,
      link_samples: 0,
      sources: 0,
    },
    timeline: [],
    top_senders: [],
    coverage: [],
    bounds: {
      node_limit: 5000,
      link_limit: 10000,
      traffic_limit: 200,
      total_nodes: 0,
      total_links: 0,
      total_traffic: 0,
      nodes_truncated: false,
      links_truncated: false,
      traffic_truncated: false,
    },
    limitations: [],
    freshness_thresholds: {},
    ...overrides,
  };
}

function baseSnapshot(sources: Snapshot["sources"]): Snapshot {
  return {
    cursor: "epoch:1",
    occurred_at: "2026-12-24T12:00:00Z",
    fixture: false,
    nodes: [],
    links: [],
    sources,
  };
}

function encryptedPacket(
  decodeState: string,
  protocol: "meshtastic" | "meshcore" = "meshtastic",
): Traffic {
  return {
    id: `pkt-${decodeState}`,
    protocol,
    network_id: "net-1",
    sender: "node-1",
    destination: null,
    packet_id: 7,
    packet_type: "encrypted",
    received_at: "2026-12-24T11:30:00Z",
    counts_as_traffic: true,
    reception_count: 1,
    observation_count: 1,
    excluded_observation_count: 0,
    receptions_truncated: false,
    provenance: "Source reports",
    receptions: [
      {
        id: "rx-1",
        source_id: "src-mqtt",
        receiver: null,
        received_at: "2026-12-24T11:30:00Z",
        connection: "mqtt",
        ingest_class: "live",
        decode_state: decodeState,
        authenticity: "broker_reported",
        via_mqtt: true,
        rssi_dbm: null,
        snr_db: null,
        evidence: "gateway_reported_reception",
        counts_as_traffic: true,
      },
    ],
  };
}

describe("workspace onboarding and empty states", () => {
  it("distinguishes an installation with zero sources and links to source setup", () => {
    const adminResult = evaluateWorkspaceEmptyStates({
      data: baseWorkspace(),
      snapshot: baseSnapshot([]),
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(adminResult.nodes).toMatchObject({
      kind: "no_sources",
      actionKind: "sources",
      actionLabel: "Connect a radio",
      actionHref: "/sources/add",
    });
    expect(adminResult.canvasNotice?.kind).toBe("no_sources");
    expect(adminResult.traffic.kind).toBe("no_sources");

    const viewerResult = evaluateWorkspaceEmptyStates({
      data: baseWorkspace(),
      snapshot: baseSnapshot([]),
      activeFilterCount: 0,
      explicitRange: false,
      canManage: false,
    });
    expect(viewerResult.nodes.actionKind).toBe("none");
    expect(viewerResult.nodes.body).toContain("admin access");
  });

  it("distinguishes disabled, disconnected, and active sources awaiting first packet without protocol branches or radio-silence claims", () => {
    const disabled = evaluateWorkspaceEmptyStates({
      data: baseWorkspace({
        sources: [
          {
            id: "s1",
            name: "Observer A",
            protocol: "meshcore",
            state: "disabled",
            capabilities: ["observe"],
            connection: "serial",
          },
        ],
        options: {
          protocols: [],
          networks: [],
          sources: [{ id: "s1", name: "Observer A" }],
          connections: ["serial"],
          evidence_types: [],
        },
      }),
      snapshot: baseSnapshot([
        {
          id: "s1",
          name: "Observer A",
          protocol: "meshcore",
          state: "disabled",
          capabilities: ["observe"],
        },
      ]),
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(disabled.nodes.kind).toBe("awaiting_first_packet");
    expect(disabled.nodes.body).toContain("turned off");

    const disconnected = evaluateWorkspaceEmptyStates({
      data: baseWorkspace({
        sources: [
          {
            id: "s2",
            name: "Observer B",
            protocol: "meshtastic",
            state: "upstream_unavailable",
            capabilities: ["observe"],
            connection: "tcp",
          },
        ],
        options: {
          protocols: [],
          networks: [],
          sources: [{ id: "s2", name: "Observer B" }],
          connections: ["tcp"],
          evidence_types: [],
        },
      }),
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(disconnected.nodes.kind).toBe("awaiting_first_packet");
    expect(disconnected.nodes.body).toContain(
      "None of your connections are working",
    );

    const active = evaluateWorkspaceEmptyStates({
      data: baseWorkspace({
        sources: [
          {
            id: "s3",
            name: "Observer C",
            protocol: "meshtastic",
            state: "subscribed",
            capabilities: ["observe"],
            connection: "mqtt",
          },
        ],
        options: {
          protocols: [],
          networks: [],
          sources: [{ id: "s3", name: "Observer C" }],
          connections: ["mqtt"],
          evidence_types: [],
        },
      }),
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(active.nodes.kind).toBe("awaiting_first_packet");
    expect(active.nodes.body).toContain("Nothing has arrived in this time");
    expect(active.nodes.body).toContain("quiet mesh");
  });

  it("shows filtered empty with Clear filters when filters or explicit ranges exclude all observations", () => {
    const filtered = evaluateWorkspaceEmptyStates({
      data: baseWorkspace(),
      snapshot: baseSnapshot([]),
      activeFilterCount: 1,
      explicitRange: false,
      canManage: true,
    });
    expect(filtered.nodes).toMatchObject({
      kind: "filtered_empty",
      title: "No radios found",
      actionKind: "clear_filters",
      actionLabel: "Clear filters",
    });
    expect(filtered.traffic.title).toBe("No packets found");
    expect(filtered.links.title).toBe("No links found");
    expect(filtered.canvasNotice?.kind).toBe("filtered_empty");
  });

  it("explains encrypted-only traffic with missing channel key and gates setup guidance by permission", () => {
    const data = baseWorkspace({
      sources: [
        {
          id: "src-mqtt",
          name: "Broker feed",
          protocol: "meshtastic",
          state: "subscribed",
          capabilities: ["observe"],
          connection: "mqtt",
        },
      ],
      options: {
        protocols: ["meshtastic"],
        networks: ["net-1"],
        sources: [{ id: "src-mqtt", name: "Broker feed" }],
        connections: ["mqtt"],
        evidence_types: [],
      },
      traffic: [
        { ...encryptedPacket("encrypted_no_matching_key"), reception_count: 2 },
      ],
      statistics: {
        nodes: 0,
        positioned_nodes: 0,
        logical_packets: 1,
        receptions: 7,
        excluded_observations: 0,
        link_samples: 0,
        sources: 1,
      },
    });

    const admin = evaluateWorkspaceEmptyStates({
      data,
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(admin.encryptedNotice).toMatchObject({
      kind: "encrypted_only",
      title: "BunnyUI cannot read these packets",
      actionKind: "sources",
      actionHref: "/sources/settings/channels",
    });
    expect(admin.encryptedNotice?.body).toContain("1 packet arrived");
    expect(admin.encryptedNotice?.actionHref).not.toContain("key");
    expect(admin.canvasNotice?.kind).toBe("encrypted_only");
    expect(admin.links.kind).toBe("encrypted_only");

    // The newest packets cannot support a claim about the whole window.
    const truncated = evaluateWorkspaceEmptyStates({
      data: { ...data, bounds: { ...data.bounds, traffic_truncated: true } },
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(truncated.encryptedNotice).toBeNull();
    expect(truncated.canvasNotice?.kind).not.toBe("encrypted_only");

    const viewer = evaluateWorkspaceEmptyStates({
      data,
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: false,
    });
    expect(viewer.encryptedNotice?.actionKind).toBe("none");
    expect(viewer.encryptedNotice?.detail).toContain("admin access");

    // PKI direct messages between other nodes are not a missing channel key.
    const pkiOnly = evaluateWorkspaceEmptyStates({
      data: { ...data, traffic: [encryptedPacket("encrypted_to_other_node")] },
      snapshot: null,
      activeFilterCount: 0,
      explicitRange: false,
      canManage: true,
    });
    expect(pkiOnly.encryptedNotice).toBeNull();
  });
});

it("does not claim all sources are disabled from a partial source overview", () => {
  const snapshot = baseSnapshot([
    {
      id: "disabled",
      name: "Synthetic source",
      protocol: "meshtastic",
      state: "disabled",
      capabilities: [],
    },
  ]);
  snapshot.bounds = {
    node_limit: 5000,
    source_limit: 5000,
    link_limit: 5000,
    total_nodes: 0,
    total_sources: 2,
    total_links: 0,
    nodes_truncated: false,
    sources_truncated: true,
    links_truncated: false,
  };
  const result = evaluateWorkspaceEmptyStates({
    data: baseWorkspace(),
    snapshot,
    activeFilterCount: 0,
    explicitRange: false,
    canManage: false,
  });
  expect(result.nodes.body).toContain("Nothing has arrived in this time");
  expect(result.nodes.kind).not.toBe("no_sources");
});
