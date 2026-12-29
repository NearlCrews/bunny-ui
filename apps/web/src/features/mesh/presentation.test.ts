import { describe, expect, it } from "vitest";
import { IMPERIAL, METRIC } from "../../shared/units";
import {
  freshnessLabel,
  linkFreshnessLimit,
  linkSampleLabel,
  positionExactness,
  resolveNodeDisplay,
} from "./labels";
import { linkPairs } from "./link-pairs";
import { barSentence, coverageLabel, trafficSentence } from "./timeline";
import type { Workspace, WorkspaceLink, WorkspaceNode } from "./types";

const position: NonNullable<WorkspaceNode["position"]> = {
  longitude: -83,
  latitude: 42,
  precision_m: null,
  origin: "reported",
  observed_at: "2026-12-22T21:00:00Z",
  freshness: "stale",
};

describe("workspace evidence presentation", () => {
  it("keeps recent reception, stale position, and unknown age labels independent", () => {
    const node: WorkspaceNode = {
      id: "fixture-ridge",
      name: "Fixture Ridge",
      protocol: "meshtastic",
      network_id: "fixture-network",
      source_id: "fixture-radio",
      watched: false,
      context_only: false,
      last_heard: "2026-12-23T11:25:00Z",
      freshness: "fresh",
      position_history: [],
      position,
    };
    expect(freshnessLabel(node.freshness)).toBe("Recent");
    expect(freshnessLabel("unknown")).toBe("Unknown");
    expect(positionExactness(position, METRIC)).toBe("Unknown");
    expect(positionExactness({ ...position, precision_bits: 0 }, METRIC)).toBe(
      "Unknown",
    );
    expect(positionExactness({ ...position, precision_bits: 15 }, METRIC)).toBe(
      "Only roughly known",
    );
    expect(positionExactness({ ...position, precision_m: 0.4 }, METRIC)).toBe(
      "Within about 1 m",
    );
    expect(positionExactness({ ...position, precision_m: 2_915 }, METRIC)).toBe(
      "Within about 2.9 km",
    );
    expect(
      positionExactness(
        {
          ...position,
          origin: "operator_override",
          precision_bits: 15,
        },
        IMPERIAL,
      ),
    ).toBe("Set by hand");
  });

  it.each([
    [0.1, "1 ft"],
    [23, "75 ft"],
    [91, "300 ft"],
    [305, "1,000 ft"],
    [2_915, "1.8 mi"],
  ])(
    "says how exact a position within %d meters is in feet or miles",
    (precision_m, words) => {
      expect(positionExactness({ ...position, precision_m }, IMPERIAL)).toBe(
        `Within about ${words}`,
      );
    },
  );

  it("resolves canonical node identities and handles unknown, unresolved, and broadcast destinations safely", () => {
    const ridge: WorkspaceNode = {
      id: "fixture-ridge",
      name: "Fixture Ridge",
      protocol: "meshtastic",
      network_id: "fixture-network",
      source_id: "fixture-radio",
      watched: true,
      context_only: false,
      last_heard: "2026-12-23T11:25:00Z",
      freshness: "fresh",
      position_history: [],
      position: null,
    };
    const fakeBroadcastNode: WorkspaceNode = {
      ...ridge,
      id: "!ffffffff",
      name: "Fake Broadcast Node",
    };
    const nodesById = new Map<string, WorkspaceNode>([
      [ridge.id, ridge],
      [fakeBroadcastNode.id, fakeBroadcastNode],
    ]);

    expect(resolveNodeDisplay("fixture-ridge", nodesById, "sender")).toEqual({
      name: "Fixture Ridge",
      knownNode: ridge,
      isBroadcast: false,
      isUnresolved: false,
    });
    expect(resolveNodeDisplay(null, nodesById, "destination")).toEqual({
      name: "Everyone, or not stated",
      knownNode: null,
      isBroadcast: false,
      isUnresolved: true,
    });
    expect(resolveNodeDisplay("!ffffffff", nodesById, "destination")).toEqual({
      name: "Broadcast",
      knownNode: null,
      isBroadcast: true,
      isUnresolved: false,
    });
    expect(
      resolveNodeDisplay("unresolved:receipt-42", nodesById, "sender"),
    ).toEqual({
      name: "Unknown sender",
      knownNode: null,
      isBroadcast: false,
      isUnresolved: true,
    });
    expect(resolveNodeDisplay("node-outside-cap", nodesById, "sender")).toEqual(
      {
        name: "node-outside-cap",
        knownNode: null,
        isBroadcast: false,
        isUnresolved: false,
      },
    );
  });

  it("formats link sample singular/plural counts and readable freshness durations", () => {
    const singleSample: WorkspaceLink = {
      id: "link-1",
      transmitter: "a",
      receiver: "b",
      reporter: "b",
      source_id: "src",
      evidence: "local_reception",
      snr_db: 5,
      observed_at: "2026-12-23T11:25:00Z",
      sample_count: 1,
      known_signal_samples: 1,
      freshness: "fresh",
      provenance: "Direct reception",
      possibly_cached_repeats: 0,
      freshness_seconds: 7200,
    };
    expect(linkSampleLabel(singleSample)).toBe(
      "1 known signal sample of 1 independent evidence sample. Possibly cached repeats: 0.",
    );
    expect(linkFreshnessLimit(singleSample)).toBe("Freshness limit: 2 hours");
    expect(
      linkFreshnessLimit({ ...singleSample, freshness_seconds: 46800 }),
    ).toBe("Freshness limit: 13 hours");
    expect(
      linkFreshnessLimit({ ...singleSample, freshness_seconds: null }),
    ).toBe("Freshness limit unknown");
  });

  it("distinguishes zero records from coverage, respecting exclusive interval ends", () => {
    const bucket: Workspace["timeline"][number] = {
      since: "2026-12-23T10:00:00Z",
      until: "2026-12-23T11:00:00Z",
      logical_packets: 0,
      receptions: 0,
      excluded_observations: 0,
    };
    const gap: Workspace["coverage"][number] = {
      source_id: "fixture-radio",
      since: "2026-12-23T11:00:00Z",
      until: "2026-12-23T12:00:00Z",
      state: "gap",
      note: "Synthetic gap",
    };
    expect(coverageLabel(bucket, [gap])).toBe("Limited or unknown");
    expect(
      coverageLabel(bucket, [
        { ...gap, since: bucket.since, until: bucket.until },
      ]),
    ).toBe("Gap");
    expect(
      coverageLabel(bucket, [
        {
          ...gap,
          since: bucket.since,
          until: bucket.until,
          state: "connected",
        },
      ]),
    ).toBe("No gap recorded");
    expect(bucket.logical_packets).toBe(0);
    expect(bucket.receptions).toBe(0);
  });

  it("says how much was heard, and names a busiest time only when there is one", () => {
    const hour = (start: number, logical_packets: number) => ({
      since: `2026-12-23T${start}:00:00Z`,
      until: `2026-12-23T${start + 1}:00:00Z`,
      logical_packets,
      receptions: 0,
      excluded_observations: 0,
    });
    const range = {
      since: "2026-12-22T12:00:00Z",
      until: "2026-12-23T12:00:00Z",
    };
    const data = (packets: number, timeline: Workspace["timeline"]) => ({
      range,
      default_range: range,
      statistics: { logical_packets: packets } as Workspace["statistics"],
      timeline,
    });
    const clock = (at: string) => at.slice(11, 16);
    expect(trafficSentence(data(1234, [hour(10, 4), hour(11, 9)]), clock)).toBe(
      "1,234 packets in the last 24 hours. The busiest hour began at 11:00.",
    );
    expect(trafficSentence(data(1, [hour(10, 0), hour(11, 0)]), clock)).toBe(
      "1 packet in the last 24 hours.",
    );
    expect(
      trafficSentence(
        { ...data(0, []), range: { ...range, since: "2026-12-20T12:00:00Z" } },
        clock,
      ),
    ).toBe("0 packets in this time.");
    expect(barSentence([hour(10, 4), hour(11, 9)])).toBe(
      "Each bar is 1 hour, and the highest is 9 packets.",
    );
    expect(barSentence([])).toBe("");
    // The service always answers with 48 intervals.
    const bar = (seconds: number) => ({
      ...hour(10, 1),
      until: new Date(
        Date.parse("2026-12-23T10:00:00Z") + seconds * 1000,
      ).toISOString(),
    });
    for (const [seconds, length] of [
      [12_600, "3 hours 30 minutes"],
      [450, "7 minutes 30 seconds"],
      [75, "1 minute 15 seconds"],
      [37.5, "about 38 seconds"],
    ] as const)
      expect(barSentence([bar(seconds)])).toBe(
        `Each bar is ${length}, and the highest is 1 packet.`,
      );
    expect(trafficSentence(data(1, [bar(75), hour(11, 0)]), clock)).toContain(
      "The busiest 1 minute 15 seconds began at 10:00.",
    );
  });

  it("joins both directions of two radios, and shows the weaker one", () => {
    const link = (
      transmitter: string,
      receiver: string,
      snr_db: number | null,
      observed_at = "2026-12-23T11:00:00Z",
    ) =>
      ({
        id: `${transmitter}${receiver}`,
        transmitter,
        receiver,
        snr_db,
        observed_at,
        evidence: "local_reception",
      }) as WorkspaceLink;
    const pairs = linkPairs([
      link("c", "d", null),
      link("a", "b", 7),
      link("b", "a", -12, "2026-12-23T11:30:00Z"),
      link("a", "c", 2),
    ]);
    expect(pairs.map(({ id, snr }) => [id, snr])).toEqual([
      ["a c", 2],
      ["a b", -12],
      ["c d", null],
    ]);
    expect(pairs[1]?.latest).toBe("2026-12-23T11:30:00Z");
    // The names keep their places, whichever direction was heard first.
    expect(linkPairs([link("b", "a", 1)])[0]?.radios).toEqual(["a", "b"]);
    // A pair is over MQTT only while neither radio heard the other one.
    const hop = {
      ...link("a", "b", null, "2026-12-23T11:59:00Z"),
      id: "hop",
      evidence: "traceroute_mqtt",
    };
    expect(linkPairs([hop])).toMatchObject([{ snr: null, mqtt: true }]);
    expect(linkPairs([hop, link("b", "a", 7)])).toMatchObject([
      { snr: 7, mqtt: false },
    ]);
  });
});
