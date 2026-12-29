import { describe, expect, it } from "vitest";
import {
  overrideProjectsIntoView,
  positionConfirmed,
  positionReason,
} from "./position-confirmation";
import type { WorkspaceNode } from "./types";

const position: NonNullable<WorkspaceNode["position"]> = {
  latitude: 0,
  longitude: 10,
  origin: "operator_override",
  observed_at: "2026-12-23T00:00:00Z",
  freshness: "fresh",
  precision_m: null,
};

const node: WorkspaceNode = {
  id: "fictional-node",
  name: "Fictional node",
  protocol: "meshtastic",
  network_id: "fictional-network",
  source_id: "fictional-source",
  watched: true,
  context_only: false,
  freshness: "unknown",
  last_heard: null,
  position_history: [],
  position,
};

describe("projected position confirmation", () => {
  const pending = {
    desired: { latitude: 0, longitude: 10 },
    baselineCursor: "epoch:1",
  };
  it("requires a newer workspace and matching override evidence, preserving zero coordinates", () => {
    expect(positionConfirmed(pending, node, "epoch:1")).toBe(false);
    expect(positionConfirmed(pending, node, "epoch:2")).toBe(true);
    expect(
      positionConfirmed(
        pending,
        { ...node, position: { ...position, origin: "position_packet" } },
        "epoch:2",
      ),
    ).toBe(false);
  });
  it("does not confirm a competing override or missing position", () => {
    expect(
      positionConfirmed(
        pending,
        { ...node, position: { ...position, longitude: 11 } },
        "epoch:2",
      ),
    ).toBe(false);
    expect(
      positionConfirmed(pending, { ...node, position: null }, "epoch:2"),
    ).toBe(false);
  });
  it("confirms removal only after override provenance disappears", () => {
    const removal = { desired: null, baselineCursor: "epoch:1" };
    expect(positionConfirmed(removal, node, "epoch:2")).toBe(false);
    expect(
      positionConfirmed(removal, { ...node, position: null }, "epoch:1"),
    ).toBe(false);
    expect(
      positionConfirmed(removal, { ...node, position: null }, "epoch:2"),
    ).toBe(true);
  });
  it("says where a place comes from, and when nobody knows", () => {
    expect(positionReason("latest")).toContain("reported this place itself");
    expect(positionReason("retained_finer")).toContain("earlier, more exact");
    expect(positionReason("operator_override")).toContain("set by hand");
    expect(positionReason("none")).toContain("does not know where");
    expect(positionReason(undefined)).toContain("does not know how");
  });

  it("distinguishes live views from historical windows for position overrides", () => {
    const now = Date.parse("2026-12-23T19:00:00Z");
    expect(
      overrideProjectsIntoView(
        {
          fixture: false,
          explicitRange: false,
          range: { until: "2026-12-23T18:59:50Z" },
        },
        now,
      ),
    ).toBe(true);
    expect(
      overrideProjectsIntoView(
        {
          fixture: false,
          explicitRange: true,
          range: { until: "2026-12-23T12:00:00Z" },
        },
        now,
      ),
    ).toBe(false);
    expect(
      overrideProjectsIntoView(
        {
          fixture: false,
          explicitRange: true,
          range: { until: "2026-12-24T12:00:00Z" },
        },
        now,
      ),
    ).toBe(true);
    expect(
      overrideProjectsIntoView(
        {
          fixture: true,
          explicitRange: false,
          range: { until: "2026-12-23T12:00:00Z" },
        },
        now,
      ),
    ).toBe(false);
    expect(
      overrideProjectsIntoView(
        {
          fixture: true,
          explicitRange: true,
          range: { until: "2026-12-24T12:00:00Z" },
        },
        now,
      ),
    ).toBe(true);
    expect(
      overrideProjectsIntoView(
        {
          fixture: true,
          explicitRange: true,
          range: { until: "2026-12-23T12:00:00Z" },
        },
        now,
      ),
    ).toBe(false);
  });
});
