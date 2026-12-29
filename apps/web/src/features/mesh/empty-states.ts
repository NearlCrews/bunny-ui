import { pluralize } from "../../shared/format";
import type { Snapshot } from "../../shared/types";
import type { Workspace } from "./types";

export type EmptyStateSurface = "nodes" | "traffic" | "links";

export type WorkspaceEmptyStateKind =
  | "no_sources"
  | "awaiting_first_packet"
  | "filtered_empty"
  | "encrypted_only"
  | "empty_window";

export interface WorkspaceEmptyState {
  readonly kind: WorkspaceEmptyStateKind;
  readonly title: string;
  readonly body: string;
  readonly detail?: string;
  readonly actionKind: "sources" | "clear_filters" | "none";
  readonly actionLabel?: string;
  readonly actionHref?: string;
}

export interface WorkspaceEmptyStateInput {
  readonly data: Workspace;
  readonly snapshot: Snapshot | null;
  readonly activeFilterCount: number;
  readonly explicitRange: boolean;
  readonly canManage: boolean;
}

export interface WorkspaceEmptyStateSummary {
  readonly nodes: WorkspaceEmptyState;
  readonly traffic: WorkspaceEmptyState;
  readonly links: WorkspaceEmptyState;
  readonly encryptedNotice: WorkspaceEmptyState | null;
  readonly canvasNotice: WorkspaceEmptyState | null;
}

const HEALTHY_SOURCE_STATES = new Set(["connected", "subscribed"]);
const DECODED_STATES = new Set([
  "decoded_by_radio",
  "decoded_by_gateway",
  "decrypted_by_hoptrellis",
  "decoded",
]);

interface SourceAvailability {
  partial: boolean;
  total: number;
  active: number;
  disabled: number;
  unavailable: number;
}

function summarizeSourceAvailability(
  data: Workspace,
  snapshot: Snapshot | null,
): SourceAvailability {
  const stateById = new Map<string, string | null>();
  for (const option of data.options.sources) {
    stateById.set(option.id, null);
  }
  for (const source of snapshot?.sources ?? []) {
    stateById.set(source.id, source.state);
  }
  for (const source of data.sources) {
    stateById.set(source.id, source.state);
  }

  let active = 0;
  let disabled = 0;
  let unavailable = 0;
  for (const state of stateById.values()) {
    if (state === null || state === "simulated") continue;
    if (state === "disabled") disabled += 1;
    else if (HEALTHY_SOURCE_STATES.has(state)) active += 1;
    else unavailable += 1;
  }

  return {
    partial: snapshot?.bounds?.sources_truncated
      ? [...stateById.values()].filter((state) => state !== null).length <
        snapshot.bounds.total_sources
      : snapshot === null && Boolean(data.options.sources_truncated),
    total: Math.max(stateById.size, snapshot?.bounds?.total_sources ?? 0),
    active,
    disabled,
    unavailable,
  };
}

function buildEncryptedOnlyState(
  data: Workspace,
  canManage: boolean,
): WorkspaceEmptyState | null {
  // The newest packets do not describe the earlier part of the window.
  if (data.bounds.traffic_truncated) return null;
  let encryptedMissingKey = 0;
  for (const packet of data.traffic) {
    if (
      packet.receptions.some(
        (reception) => reception.decode_state === "encrypted_no_matching_key",
      )
    )
      encryptedMissingKey += 1;
    if (
      packet.receptions.some((reception) =>
        DECODED_STATES.has(reception.decode_state),
      )
    )
      return null;
  }
  if (encryptedMissingKey === 0) return null;

  return {
    kind: "encrypted_only",
    title: "BunnyUI cannot read these packets",
    body: `${pluralize(encryptedMissingKey, "packet")} arrived encrypted, and BunnyUI does not have the key of their channel. Names, positions, and links are missing.`,
    detail: canManage
      ? undefined
      : "A person with admin access can add the key.",
    actionKind: canManage ? "sources" : "none",
    actionLabel: "Add a channel password",
    actionHref: "/sources/settings/channels",
  };
}

function buildNoSourcesState(canManage: boolean): WorkspaceEmptyState {
  return {
    kind: "no_sources",
    title: "Connect your radio",
    body: canManage
      ? "BunnyUI shows what your radio hears, and nothing is connected yet."
      : "Nothing is connected yet. A person with admin access can connect a radio.",
    actionKind: canManage ? "sources" : "none",
    actionLabel: "Connect a radio",
    actionHref: "/sources/add",
  };
}

/** The notice above every page names the connection that has a problem. */
function buildAwaitingFirstPacketState({
  partial,
  active,
  disabled,
  unavailable,
}: SourceAvailability): WorkspaceEmptyState {
  let body =
    "Nothing has arrived in this time. On a quiet mesh, this can take a few hours.";
  // A part of the connections cannot speak for all of them.
  if (!partial && !active && (unavailable || disabled))
    body = unavailable
      ? "None of your connections are working, so BunnyUI hears nothing."
      : "Your connections are turned off, so BunnyUI hears nothing.";
  return {
    kind: "awaiting_first_packet",
    title: "Nothing heard yet",
    body,
    actionKind: "sources",
    actionLabel: "Open Connections",
    actionHref: "/sources",
  };
}

const NOUNS: Record<EmptyStateSurface, string> = {
  nodes: "radios",
  traffic: "packets",
  links: "links",
};

/** Nothing reported does not mean that there is nothing. */
function buildEmptyState(
  surface: EmptyStateSurface,
  filtered: boolean,
): WorkspaceEmptyState {
  return {
    kind: filtered ? "filtered_empty" : "empty_window",
    title: `No ${NOUNS[surface]} ${filtered ? "found" : "in this time"}`,
    body:
      surface === "links"
        ? filtered
          ? "No link matches these filters."
          : "No radio reported which others it hears. They can still hear each other."
        : "BunnyUI knows only what your radios heard.",
    actionKind: filtered ? "clear_filters" : "none",
    actionLabel: "Clear filters",
  };
}

function buildSurfaceEmptyState(
  surface: EmptyStateSurface,
  input: WorkspaceEmptyStateInput,
  availability: SourceAvailability,
  encryptedNotice: WorkspaceEmptyState | null,
): WorkspaceEmptyState {
  const { data, activeFilterCount, explicitRange, canManage } = input;
  const filtered = activeFilterCount > 0 || explicitRange;

  if (
    !data.fixture &&
    availability.total === 0 &&
    !availability.partial &&
    !filtered
  ) {
    return buildNoSourcesState(canManage);
  }
  if (filtered) {
    return buildEmptyState(surface, true);
  }
  if (encryptedNotice) {
    return encryptedNotice;
  }
  const noTrafficRecorded =
    data.statistics.logical_packets === 0 &&
    data.statistics.receptions === 0 &&
    data.traffic.length === 0;
  if (
    !data.fixture &&
    availability.total > 0 &&
    (surface !== "links" || noTrafficRecorded)
  ) {
    return buildAwaitingFirstPacketState(availability);
  }
  return buildEmptyState(surface, false);
}

export function evaluateWorkspaceEmptyStates(
  input: WorkspaceEmptyStateInput,
): WorkspaceEmptyStateSummary {
  const availability = summarizeSourceAvailability(input.data, input.snapshot);
  const encryptedNotice = buildEncryptedOnlyState(input.data, input.canManage);
  const nodes = buildSurfaceEmptyState(
    "nodes",
    input,
    availability,
    encryptedNotice,
  );
  const traffic = buildSurfaceEmptyState(
    "traffic",
    input,
    availability,
    encryptedNotice,
  );
  const links = buildSurfaceEmptyState(
    "links",
    input,
    availability,
    encryptedNotice,
  );

  let canvasNotice: WorkspaceEmptyState | null = null;
  if (encryptedNotice) {
    canvasNotice = encryptedNotice;
  } else if (
    input.data.nodes.length === 0 &&
    (nodes.kind === "no_sources" ||
      nodes.kind === "awaiting_first_packet" ||
      nodes.kind === "filtered_empty")
  ) {
    canvasNotice = nodes;
  }

  return {
    nodes,
    traffic,
    links,
    encryptedNotice,
    canvasNotice,
  };
}
