import { describe, expect, it } from "vitest";
import { frozenAt, links, linksFor, nodeById, nodes } from "./fixtures";

describe("isolated rendering fixtures", () => {
  it("provides deterministic synthetic identities and the agreed growth dataset", () => {
    expect(nodes).toHaveLength(5_000);
    expect(links).toHaveLength(10_000);
    expect(nodes[0]?.id).toBe("synthetic-0001");
    expect(nodes.at(-1)?.id).toBe("synthetic-5000");
    expect(nodeById.size).toBe(5_000);
    expect(new Set(links.map((link) => link.id)).size).toBe(10_000);
    expect(frozenAt).toBe("2026-12-23T00:00:00Z");
  });

  it("places 1,000 nodes at 50 shared coordinates to exercise overlap", () => {
    const positions = nodes
      .slice(0, 1_000)
      .map((node) => `${node.longitude},${node.latitude}`);
    expect(new Set(positions).size).toBe(50);
    expect(
      positions.filter((position) => position === positions[0]),
    ).toHaveLength(20);
    expect(
      new Set(nodes.map((node) => `${node.longitude},${node.latitude}`)).size,
    ).toBe(4_050);
  });

  it("preserves direction, source, and protocol without inventing reverse RF links", () => {
    const directions = new Set(
      links.map((link) => `${link.transmitter}>${link.receiver}`),
    );
    for (const link of links) {
      expect(nodeById.get(link.transmitter)?.protocol).toBe(
        nodeById.get(link.receiver)?.protocol,
      );
      expect(directions.has(`${link.receiver}>${link.transmitter}`)).toBe(
        false,
      );
      expect(link.source).toMatch(/^Synthetic /);
      expect(Date.parse(link.observedAt)).toBeLessThan(Date.parse(frozenAt));
    }
    expect(linksFor("synthetic-0001")).toHaveLength(4);
    expect(
      links.filter((link) => link.evidence === "Reported neighbor"),
    ).toHaveLength(2_500);
  });

  it("retains zero SNR as a real measurement", () => {
    expect(links.find((link) => link.id === "synthetic-0090-1")?.snr).toBe(0);
  });
});
