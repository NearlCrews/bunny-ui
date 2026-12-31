import { describe, expect, it } from "vitest";
import type { Snapshot } from "../../shared/types";
import { heardWithin } from "./heard-within";
import { emptyFilters } from "./query";
import type { Workspace } from "./types";
import {
  buildWorkspaceScene,
  emptyWorkspaceContext,
  parseWorkspaceUrl,
  serializeWorkspaceSearch,
  summarizeCollectionHealth,
  toFilterDraft,
  workspaceApiQuery,
  workspaceContextKey,
  workspaceHref,
} from "./workspace-context";

function snapshotWithSources(
  sources: Snapshot["sources"],
  fixture = false,
): Snapshot {
  return {
    cursor: "epoch:1",
    occurred_at: "2026-12-23T12:00:00Z",
    fixture,
    nodes: [],
    links: [],
    sources,
  };
}

describe("workspace URL context persistence", () => {
  it("round-trips non-secret filters, UTC ranges, and node selection", () => {
    const context = {
      filters: {
        ...emptyFilters(),
        search: "Ridge + west",
        protocol: "meshcore",
        network: "net-west",
        source: "src-alpha",
        connection: "tcp",
        evidence: "reported_neighbor",
        watched: "true",
        node: "meshcore:4a9f1c",
        since: "2026-12-22T12:00:00.000Z",
        until: "2026-12-23T12:00:00.000Z",
      },
      selection: { kind: "node" as const, id: "meshcore:4a9f1c" },
    };
    const search = serializeWorkspaceSearch(context);
    const parsed = parseWorkspaceUrl(search);
    expect(parsed.sanitized).toBe(false);
    expect(parsed.context).toEqual(context);
    expect(workspaceHref("topology", context)).toBe(
      `/topology${serializeWorkspaceSearch(context)}`,
    );
  });

  it("ignores unknown, invalid, duplicate, and secret-like parameters safely", () => {
    const parsed = parseWorkspaceUrl(
      "?token=ht_api_secret&api_key=abc&password=pw&decode=plaintext&protocol=lora&connection=carrier&evidence=magic&watched=yes&since=2026-12-23T12:00:00Z&until=2026-12-22T12:00:00Z&selected_kind=secret&selected=bad&drawer=unknown&search=Ridge&network=net-1&network=net-2",
    );
    expect(parsed.sanitized).toBe(true);
    expect(parsed.context.filters).toEqual({
      ...emptyFilters(),
      search: "Ridge",
    });
    expect(parsed.context.selection).toBeNull();
    const cleanSearch = serializeWorkspaceSearch(parsed.context);
    expect(cleanSearch).toBe("?search=Ridge");
    expect(cleanSearch).not.toContain("token");
    expect(cleanSearch).not.toContain("password");
    expect(cleanSearch).not.toContain("decode");
  });

  it("rejects control characters, oversized identifiers, and partial time bounds", () => {
    const oversized = "a".repeat(121);
    const parsed = parseWorkspaceUrl(
      `?search=${oversized}&source=bad%00id&since=2026-12-22T12:00Z&selected_kind=link&selected=ok%0Aid`,
    );
    expect(parsed.sanitized).toBe(true);
    expect(parsed.context).toEqual(emptyWorkspaceContext());
  });

  it("keeps the selection out of domain API queries and in context keys", () => {
    const context = {
      filters: {
        ...emptyFilters(),
        protocol: "meshtastic",
        since: "2026-12-22T12:00:00.000Z",
        until: "2026-12-23T12:00:00.000Z",
        heard: "3",
      },
      selection: { kind: "packet" as const, id: "pkt-1" },
    };
    const apiQuery = new URLSearchParams(workspaceApiQuery(context.filters));
    expect(apiQuery.get("protocol")).toBe("meshtastic");
    expect(apiQuery.get("since")).toBe("2026-12-22T12:00:00.000Z");
    expect(apiQuery.get("until")).toBe("2026-12-23T12:00:00.000Z");
    expect(apiQuery.has("selected")).toBe(false);
    expect(apiQuery.has("selected_kind")).toBe(false);

    expect(workspaceContextKey(context)).toBe(
      serializeWorkspaceSearch(context),
    );
    expect(toFilterDraft(context.filters)).toMatchObject({
      since: "2026-12-22T07:00",
      until: "2026-12-23T07:00",
    });
  });
});

describe("collection health", () => {
  it("distinguishes replay, collecting, attention counts, and stopped collection from snapshot", () => {
    expect(summarizeCollectionHealth(null).kind).toBe("checking");
    expect(summarizeCollectionHealth(snapshotWithSources([], true)).kind).toBe(
      "replay",
    );
    expect(summarizeCollectionHealth(snapshotWithSources([], false)).kind).toBe(
      "empty",
    );

    const collecting = summarizeCollectionHealth(
      snapshotWithSources([
        {
          id: "s1",
          name: "Local Radio",
          protocol: "meshtastic",
          state: "connected",
          capabilities: ["observe"],
        },
        {
          id: "s2",
          name: "Disabled MQTT",
          protocol: "meshtastic",
          state: "disabled",
          capabilities: ["observe"],
        },
      ]),
    );
    expect(collecting.kind).toBe("collecting");
    expect(collecting.label).toBe("Working");

    const attention = summarizeCollectionHealth(
      snapshotWithSources([
        {
          id: "s1",
          name: "Local Radio",
          protocol: "meshtastic",
          state: "connected",
          capabilities: ["observe"],
        },
        {
          id: "s2",
          name: "Gateway",
          protocol: "meshtastic",
          state: "upstream_unavailable",
          capabilities: ["observe"],
        },
        {
          id: "s3",
          name: "Companion",
          protocol: "meshcore",
          state: "unknown",
          capabilities: ["observe"],
        },
      ]),
    );
    expect(attention.kind).toBe("attention");
    expect(attention.attentionCount).toBe(2);
    expect(attention.label).toBe("2 connections need a look");

    const stopped = summarizeCollectionHealth(
      snapshotWithSources([
        {
          id: "s1",
          name: "Local Radio",
          protocol: "meshtastic",
          state: "disabled",
          capabilities: ["observe"],
        },
      ]),
    );
    expect(stopped.kind).toBe("stopped");
    expect(stopped.label).toBe("Turned off");
  });
});

describe("processing problems in collection health", () => {
  function source(id: string, state: string): Snapshot["sources"][number] {
    return {
      id,
      name: id,
      protocol: "meshtastic",
      state,
      capabilities: ["observe"],
    };
  }
  const healthy = [source("s1", "connected"), source("s2", "disabled")];
  const failing = [
    source("s1", "connected"),
    source("s2", "upstream_unavailable"),
  ];

  it("reports unprocessed records while every enabled source looks healthy", () => {
    const health = summarizeCollectionHealth({
      ...snapshotWithSources(healthy),
      quarantined_work: 1,
      partition_days_ahead: 7,
    });
    expect(health).toEqual({
      kind: "attention",
      label: "Storage has a problem",
      attentionCount: 0,
      activeCount: 1,
      disabledCount: 1,
      processingIssueCount: 1,
      processing: "1 record could not be processed.",
    });
  });

  it("reports storage headroom only below two prepared days", () => {
    const withDays = (days: number) =>
      summarizeCollectionHealth({
        ...snapshotWithSources(healthy),
        quarantined_work: 0,
        partition_days_ahead: days,
      });
    for (const days of [2, 7]) {
      expect(withDays(days).kind).toBe("collecting");
      expect(withDays(days).processingIssueCount).toBe(0);
    }
    for (const [days, text] of [
      [0, "only 0 more days"],
      [1, "only 1 more day,"],
    ] as const) {
      expect(withDays(days).kind).toBe("attention");
      expect(withDays(days).label).toBe("Storage has a problem");
      expect(withDays(days).processing).toContain(text);
      expect(withDays(days).attentionCount).toBe(0);
    }
  });

  it("counts sources apart from processing problems when both need attention", () => {
    const health = summarizeCollectionHealth({
      ...snapshotWithSources(failing),
      quarantined_work: 3,
      partition_days_ahead: 0,
    });
    expect(health.label).toBe("1 connection needs a look");
    expect(health.attentionCount).toBe(1);
    expect(health.processingIssueCount).toBe(2);
    expect(health.activeCount).toBe(1);
    expect(health.processing).toContain("3 records could not be processed.");
    expect(health.processing).toContain("only 0 more days");
  });

  it("treats missing measurements from an older server as unknown, not failed", () => {
    const older = summarizeCollectionHealth(snapshotWithSources(healthy));
    expect(older.kind).toBe("collecting");
    expect([older.activeCount, older.disabledCount]).toEqual([1, 1]);
    expect(older.processing).toBeUndefined();
    expect(older.processingIssueCount).toBe(0);
    const unreported = {
      ...snapshotWithSources(healthy),
      quarantined_work: 0,
      partition_days_ahead: null,
    };
    expect(summarizeCollectionHealth(unreported)).toEqual(older);
  });

  it("does not hide a processing problem behind replay, empty, or stopped collection", () => {
    const withRecords = (sources: Snapshot["sources"], fixture = false) =>
      summarizeCollectionHealth({
        ...snapshotWithSources(sources, fixture),
        quarantined_work: 2,
      });
    const replay = withRecords([], true);
    expect([replay.kind, replay.label]).toEqual(["replay", "Demonstration"]);
    const empty = withRecords([]);
    const stopped = withRecords([source("s1", "disabled")]);
    for (const health of [empty, stopped]) {
      expect(health.kind).toBe("attention");
      expect(health.label).toBe("Storage has a problem");
      expect(health.attentionCount).toBe(0);
    }
    expect(stopped.disabledCount).toBe(1);
    for (const health of [replay, empty, stopped]) {
      expect(health.processing).toContain("2 records could not be processed.");
    }
  });
});

it("never derives complete source health from a truncated snapshot", () => {
  const bounds: NonNullable<Snapshot["bounds"]> = {
    node_limit: 5000,
    source_limit: 5000,
    link_limit: 5000,
    total_nodes: 0,
    total_sources: 10,
    total_links: 0,
    nodes_truncated: false,
    sources_truncated: true,
    links_truncated: false,
  };
  for (const states of [[], ["connected"], ["disabled"]]) {
    const sources: Snapshot["sources"] = states.map((state, index) => ({
      id: `source-${index}`,
      name: "Synthetic source",
      protocol: "meshtastic",
      state,
      capabilities: [],
    }));
    const snapshot = { ...snapshotWithSources(sources), bounds };
    const health = summarizeCollectionHealth(snapshot);
    expect(health.kind).toBe("attention");
    expect(health.label).toBe("Some connections are not listed");
    expect(summarizeCollectionHealth({ ...snapshot, fixture: true }).kind).toBe(
      "replay",
    );
    const processing = summarizeCollectionHealth({
      ...snapshot,
      quarantined_work: 1,
    });
    expect(processing.kind).toBe("attention");
    expect(processing.processingIssueCount).toBe(1);
  }
});

describe("a page of one radio", () => {
  const href = (search: string) =>
    workspaceHref("map", parseWorkspaceUrl(search).context);

  it("has its own address, which survives a reload", () => {
    const search = "?selected_kind=node&selected=n1&selected_page=key";
    expect(parseWorkspaceUrl(search)).toMatchObject({
      context: { selection: { kind: "node", id: "n1", tool: "key" } },
      sanitized: false,
    });
    expect(href(search)).toBe(`/map${search}`);
  });

  it.each([
    "?selected_kind=node&selected=n1&selected_page=toString",
    "?selected_kind=node&selected=n1&selected_page=",
    "?selected_kind=link&selected=l1&selected_page=key",
  ])("ignores an unknown page, and one without a radio: %s", (search) => {
    const parsed = parseWorkspaceUrl(search);
    expect(parsed.sanitized).toBe(true);
    expect(parsed.context.selection).not.toHaveProperty("tool");
    expect(href(search)).not.toContain("selected_page");
  });
});

describe("the scene of a workspace answer", () => {
  const answer = (links_truncated: boolean) =>
    ({
      nodes: ["a", "b"].map((id) => ({
        id,
        name: id,
        protocol: "meshtastic",
        own_source_id: id === "a" ? "source" : null,
        last_heard:
          id === "a" ? "2026-12-29T11:59:00Z" : "2026-12-29T01:00:00Z",
      })),
      links: [
        {
          id: "ab",
          transmitter: "b",
          receiver: "a",
          reporter: "a",
          evidence: "reported_neighbor",
          observed_at: "2026-12-29T01:00:00Z",
        },
      ],
      range: { since: "2026-12-28T12:00:00Z", until: "2026-12-29T12:00:00Z" },
      statistics: {},
      bounds: { nodes_truncated: false, links_truncated, total_links: 12_000 },
    }) as unknown as Workspace;
  const build = (
    data: Workspace | null,
    reporter: string | null = null,
    loaded?: number,
  ) =>
    buildWorkspaceScene(
      data,
      null,
      null,
      undefined,
      null,
      reporter,
      false,
      undefined,
      loaded,
    );

  it("counts the reports only when the server left some out", () => {
    expect(build(null).reports).toBeUndefined();
    expect(build(answer(false)).reports).toBeUndefined();
    expect(build(answer(true)).reports).toEqual({ loaded: 1, total: 12_000 });
  });

  it("counts what the server sent, whatever this browser hides", () => {
    const quiet = heardWithin(answer(true), 1);
    expect(quiet.links).toEqual([]);
    expect(build(quiet, null, 10_000).reports).toEqual({
      loaded: 10_000,
      total: 12_000,
    });
  });

  it("does not count on the page of what one radio reported", () => {
    const scene = build(answer(true), "a", 10_000);
    expect(scene.focusedReporter).toBe("a");
    expect(scene.links).toHaveLength(1);
    expect(scene.reports).toBeUndefined();
  });

  it("hands on the choice for all lines, which the address never holds", () => {
    for (const choice of [null, true, false])
      expect(buildWorkspaceScene(answer(false), "b", choice).showAllLinks).toBe(
        choice,
      );
    expect(
      parseWorkspaceUrl("?lines=all&selected_kind=node&selected=b"),
    ).toMatchObject({ sanitized: true });
    expect(
      serializeWorkspaceSearch({
        filters: emptyFilters(),
        selection: { kind: "node", id: "b" },
      }),
    ).toBe("?selected_kind=node&selected=b");
  });
});
