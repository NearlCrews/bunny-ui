import { hasExplicitRange } from "./query";
import type { Workspace, WorkspaceNode } from "./types";

const HOUR = 3_600_000;
/** What the server covers when nobody chooses a time. */
const USUAL_HOURS = 24;

/** The steps of the slider. After the last one, it shows every radio. */
export const HEARD_HOURS = [1, 3, 6, 12, 24, 72, 168] as const;

export const heardWords = (hours: number): string =>
  !hours
    ? "any time"
    : hours === 1
      ? "last hour"
      : hours > USUAL_HOURS
        ? `last ${hours / USUAL_HOURS} days`
        : `last ${hours} hours`;

/** Leaves out the radios that were quiet for longer. A person's own radios stay. */
export function heardRadios(
  nodes: readonly WorkspaceNode[],
  { range }: Pick<Workspace, "range">,
  hours: number,
): WorkspaceNode[] {
  const from = Date.parse(range.until) - hours * HOUR;
  return nodes.filter(
    ({ own_source_id, last_heard }) =>
      !hours || own_source_id || (last_heard && Date.parse(last_heard) >= from),
  );
}

export function heardWithin(data: Workspace, hours: number): Workspace {
  const nodes = heardRadios(data.nodes, data, hours);
  const ids = new Set(nodes.map(({ id }) => id));
  return {
    ...data,
    nodes,
    links: data.links.filter(({ transmitter, receiver, reporter }) =>
      [transmitter, receiver, reporter].every((id) => ids.has(id)),
    ),
    statistics: {
      ...data.statistics,
      nodes: nodes.filter((node) => !node.context_only).length,
    },
  };
}

/** More than a day needs an earlier start, which moves on with each request. */
export function wideRange(
  hours: number,
  query: string,
  shown: Workspace | null,
): string {
  if (hours <= USUAL_HOURS || hasExplicitRange(query)) return "";
  const until = shown?.fixture ? Date.parse(shown.range.until) : Date.now();
  const range = new URLSearchParams({
    since: new Date(until - hours * HOUR).toISOString(),
    until: new Date(until).toISOString(),
  });
  return `${query ? "&" : ""}${range.toString()}`;
}
