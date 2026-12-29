import type { PreparedScene } from "../../rendering/scene";
import { byRecency, isListed } from "./radio-words";
import type { Workspace, WorkspaceNode } from "./types";

export interface GraphEmptyWords {
  title: string;
  body: string;
  action: "clear" | "map" | { open: WorkspaceNode };
}

/** The most recent radio whose route the person's own radio can trace. */
function traceable(nodes: readonly WorkspaceNode[]): WorkspaceNode | undefined {
  const networks = new Set(
    nodes
      .filter((node) => node.own_source_id && node.protocol === "meshtastic")
      .map((node) => node.network_id),
  );
  return nodes
    .filter(
      (node) =>
        isListed(node) &&
        node.protocol === "meshtastic" &&
        networks.has(node.network_id),
    )
    .sort(byRecency)[0];
}

/** Why the graph has no line. Not known and not shown are different answers. */
export function graphEmptyWords(
  { nodes }: Pick<Workspace, "nodes">,
  filtered: boolean,
): GraphEmptyWords {
  if (filtered)
    return {
      title: "No line matches your filters",
      body: "Your filters or the chosen time can hide lines. Clear them to see the last 24 hours.",
      action: "clear",
    };
  const open = traceable(nodes);
  // Only Meshtastic radios report neighbors and answer a traced route.
  const reports = nodes.some((node) => node.protocol === "meshtastic");
  return {
    title: "BunnyUI does not know yet who hears whom",
    body: `Nothing in the last 24 hours shows it. A line appears when a radio hears another one directly${
      reports ? ", reports its neighbors, or answers a traceroute" : ""
    }.`,
    action: open ? { open } : "map",
  };
}

/** What a press shows, and what the graph leaves out. */
export function graphSentence({
  links,
  leftOut,
}: Pick<PreparedScene, "links" | "leftOut">): string {
  const choose = links.length
    ? "Choose a radio."
    : "Choose a radio to see its lines.";
  if (!leftOut) return choose;
  return `${choose} ${
    leftOut === 1
      ? "1 radio without a known line is not drawn."
      : `${leftOut.toLocaleString("en-US")} radios without a known line are not drawn.`
  }`;
}
