import { describe, expect, it } from "vitest";
import { isCut, withRadio } from "./one-radio";
import type { Workspace } from "./types";

const answer = (nodes: string[], links: string[]) =>
  ({
    nodes: nodes.map((id) => ({ id })),
    links: links.map((id) => ({ id })),
    statistics: { nodes: 9000 },
  }) as Workspace;

describe("one radio of a very large mesh", () => {
  it("adds what the cut answer left out, once", () => {
    const all = withRadio(
      answer(["a", "b"], ["ab"]),
      answer(["b", "z"], ["ab", "bz"]),
    );
    expect(all.nodes.map(({ id }) => id)).toEqual(["a", "b", "z"]);
    expect(all.links.map(({ id }) => id)).toEqual(["ab", "bz"]);
    expect(all.statistics.nodes).toBe(9000);
  });

  it("knows an answer that is cut", () => {
    const bounds = (nodes_truncated: boolean, links_truncated: boolean) =>
      ({ bounds: { nodes_truncated, links_truncated } }) as Workspace;
    expect(isCut(bounds(false, false))).toBe(false);
    expect(isCut(bounds(true, false))).toBe(true);
    expect(isCut(bounds(false, true))).toBe(true);
  });
});
