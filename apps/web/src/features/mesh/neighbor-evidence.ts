import type { WorkspaceLink } from "./types";

export interface RequestedNeighbors {
  at: number;
  heard: ReadonlySet<string>;
}

/** A report says which other radios the reporter heard in this direction. */
export function isReportedConnection(link: WorkspaceLink, reporter: string) {
  return (
    link.evidence === "reported_neighbor" &&
    link.reporter === reporter &&
    link.receiver === reporter
  );
}

export function reportedConnections(
  links: readonly WorkspaceLink[],
  reporter: string,
): WorkspaceLink[] {
  return links.filter((link) => isReportedConnection(link, reporter));
}
