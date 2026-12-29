import type { Workspace } from "./types";

/** The list of radios or links is too long for one answer. */
export const isCut = ({ bounds }: Pick<Workspace, "bounds">): boolean =>
  bounds.nodes_truncated || bounds.links_truncated;

function joined<T extends { id: string }>(all: T[], some: T[]): T[] {
  const ids = new Set(all.map(({ id }) => id));
  return [...all, ...some.filter(({ id }) => !ids.has(id))];
}

/** Adds everything about one radio to an answer that is cut. The totals stay. */
export function withRadio(
  data: Workspace,
  about: Pick<Workspace, "nodes" | "links">,
): Workspace {
  return {
    ...data,
    nodes: joined(data.nodes, about.nodes),
    links: joined(data.links, about.links),
  };
}
