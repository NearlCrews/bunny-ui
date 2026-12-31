import { describe, expect, it } from "vitest";
import { graphEmptyWords, graphSentence } from "./graph-words";
import type { WorkspaceNode } from "./types";

const radio = (
  id: string,
  values: Partial<WorkspaceNode> = {},
): WorkspaceNode => ({
  id,
  name: id,
  protocol: "meshtastic",
  network_id: "mesh",
  source_id: "source",
  watched: false,
  context_only: false,
  last_heard: "2026-12-26T12:00:00Z",
  freshness: "fresh",
  position: null,
  position_history: [],
  ...values,
});
const own = radio("own", { own_source_id: "source" });

describe("a graph without a line", () => {
  it("opens the radio that was heard last, because its route can be traced", () => {
    const words = graphEmptyWords(
      {
        nodes: [
          own,
          radio("old"),
          radio("recent", { last_heard: "2026-12-26T12:30:00Z" }),
          radio("elsewhere", {
            last_heard: "2026-12-26T12:40:00Z",
            network_id: "other",
          }),
          radio("end-of-a-link", {
            last_heard: "2026-12-26T12:50:00Z",
            context_only: true,
          }),
        ],
      },
      false,
    );
    expect(words.title).toBe("BunnyUI does not know yet who hears whom");
    expect(words.action).toMatchObject({ open: { id: "recent" } });
  });

  it("opens the map when no own radio can trace a route", () => {
    expect(graphEmptyWords({ nodes: [radio("a")] }, false).action).toBe("map");
    expect(graphEmptyWords({ nodes: [own] }, false).action).toBe("map");
    const core = { protocol: "meshcore" } as const;
    const words = graphEmptyWords(
      { nodes: [radio("own", { ...own, ...core }), radio("a", core)] },
      false,
    );
    expect(words.action).toBe("map");
    // MeshCore radios report no neighbors to BunnyUI, and no route.
    expect(words.body).not.toContain("neighbors");
    expect(words.body).not.toContain("route");
  });

  it("does not claim that nothing is known while filters can hide lines", () => {
    const words = graphEmptyWords({ nodes: [own, radio("a")] }, true);
    expect(words.title).toBe("No line matches your filters");
    expect(words.action).toBe("clear");
  });
});

describe("the sentence above the list", () => {
  const links = [
    {
      id: "a",
      transmitter: "a",
      receiver: "b",
      evidence: "neighbor_report",
      snr_db: null,
      owner: "other" as const,
    },
  ];
  it("counts the radios that the graph leaves out", () => {
    expect(graphSentence({ links, leftOut: 0 })).toBe("Choose a radio.");
    expect(graphSentence({ links, leftOut: 1 })).toBe(
      "Choose a radio. 1 radio without a known line is not drawn.",
    );
    expect(graphSentence({ links, leftOut: 1_242 })).toBe(
      "Choose a radio. 1,242 radios without a known line are not drawn.",
    );
  });
  it("says how to see lines when there are too many to draw", () => {
    expect(graphSentence({ links: [], leftOut: 0 })).toBe(
      "Choose a radio to see its lines.",
    );
  });
});
