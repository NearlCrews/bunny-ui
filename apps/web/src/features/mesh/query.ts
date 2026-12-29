import { parseMoment } from "../../shared/time-input";

export type MeshView = "map" | "topology" | "traffic" | "nodes" | "links";

export const VALID_PROTOCOLS = ["meshtastic", "meshcore"] as const;
export const VALID_CONNECTIONS = [
  "serial",
  "bluetooth",
  "tcp",
  "mqtt",
] as const;
export const VALID_EVIDENCE_TYPES = [
  "local_reception",
  "gateway_reported_reception",
  "relayed_reception",
  "reported_neighbor",
  "traceroute",
] as const;
export const VALID_WATCHED = ["true", "false"] as const;

export interface WorkspaceFilters {
  search: string;
  protocol: string;
  network: string;
  source: string;
  connection: string;
  evidence: string;
  watched: string;
  node: string;
  since: string;
  until: string;
  /** Hours. The map hides radios that were not heard for longer. */
  heard: string;
}

export const emptyFilters = (): WorkspaceFilters => ({
  search: "",
  protocol: "",
  network: "",
  source: "",
  connection: "",
  evidence: "",
  watched: "",
  node: "",
  since: "",
  until: "",
  heard: "",
});

export function workspaceQuery(filters: WorkspaceFilters): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value.trim()) query.set(key, value.trim());
  }
  return query.toString();
}

/** A start and an end are one filter. */
export function countActiveFilters({
  since,
  until,
  ...filters
}: WorkspaceFilters): number {
  return [...Object.values(filters), since.trim() && until].filter((value) =>
    value.trim(),
  ).length;
}

export function hasExplicitRange(query: string): boolean {
  const params = new URLSearchParams(query);
  return params.has("since") || params.has("until");
}

export function utcRange(
  since: string,
  until: string,
): { since: string; until: string } {
  const start = parseMoment(since);
  const end = parseMoment(until);
  const elapsed = start && end ? end.valueOf() - start.valueOf() : Number.NaN;
  if (
    !start ||
    !end ||
    Number.isNaN(elapsed) ||
    elapsed <= 0 ||
    elapsed > 31 * 86_400_000
  ) {
    throw new Error(
      "Choose a start before the end, no more than 31 days apart.",
    );
  }
  return { since: start.toISOString(), until: end.toISOString() };
}
