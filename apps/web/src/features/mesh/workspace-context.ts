import type { Scene } from "../../rendering/contracts";
import { toLocalInput } from "../../shared/time-input";
import type { Snapshot } from "../../shared/types";
import { HEARD_HOURS } from "./heard-within";
import {
  isReportedConnection,
  type RequestedNeighbors,
  reportedConnections,
} from "./neighbor-evidence";
import {
  emptyFilters,
  type MeshView,
  utcRange,
  VALID_CONNECTIONS,
  VALID_EVIDENCE_TYPES,
  VALID_PROTOCOLS,
  VALID_WATCHED,
  type WorkspaceFilters,
  workspaceQuery,
} from "./query";
import {
  RADIO_TOOLS,
  type RadioTool,
  type Selection,
  type Workspace,
} from "./types";

export interface WorkspaceContext {
  filters: WorkspaceFilters;
  selection: Selection;
}

export interface ParsedWorkspaceUrl {
  context: WorkspaceContext;
  sanitized: boolean;
}

export interface CollectionHealth {
  kind:
    | "checking"
    | "replay"
    | "empty"
    | "collecting"
    | "attention"
    | "stopped";
  label: string;
  /** Sources that need attention. Processing issues are never counted here. */
  attentionCount: number;
  activeCount: number;
  disabledCount: number;
  processingIssueCount: number;
  /** What is wrong with the processing, in sentences. */
  processing?: string;
}

const VALID_VIEWS = new Set<string>([
  "map",
  "topology",
  "traffic",
  "nodes",
  "links",
]);
const VALID_SELECTION_KINDS = new Set<string>(["node", "link", "packet"]);
const VALID_PROTOCOL_SET = new Set<string>(VALID_PROTOCOLS);
const VALID_CONNECTION_SET = new Set<string>(VALID_CONNECTIONS);
const VALID_EVIDENCE_SET = new Set<string>(VALID_EVIDENCE_TYPES);
const VALID_WATCHED_SET = new Set<string>(VALID_WATCHED);
const VALID_HEARD_SET = new Set<string>(HEARD_HOURS.map(String));
const ALLOWED_URL_KEYS = new Set<string>([
  "search",
  "protocol",
  "network",
  "source",
  "connection",
  "evidence",
  "watched",
  "node",
  "since",
  "until",
  "heard",
  "selected_kind",
  "selected",
  "selected_page",
]);
/** A connection that lost some reports still listens. */
const HEALTHY_SOURCE_STATES = new Set<string>([
  "connected",
  "limited",
  "subscribed",
]);
const MIN_STORAGE_DAYS_AHEAD = 2;
const MAX_FILTER_LENGTH = 120;
const MAX_SELECTION_LENGTH = 160;

export function emptyWorkspaceContext(): WorkspaceContext {
  return {
    filters: emptyFilters(),
    selection: null,
  };
}

export function isWorkspaceView(value: string): value is MeshView {
  return VALID_VIEWS.has(value);
}

function hasControlCharacter(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code < 32 || code === 127) return true;
  }
  return false;
}

function safeText(value: string, maxLength: number): string | null {
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLength || hasControlCharacter(trimmed)) {
    return null;
  }
  return trimmed;
}

export function parseWorkspaceUrl(search: string): ParsedWorkspaceUrl {
  const params = new URLSearchParams(search);
  const filters = emptyFilters();
  let selection: Selection = null;
  let sanitized = false;

  const seenKeys = new Set<string>();
  for (const key of params.keys()) {
    if (!ALLOWED_URL_KEYS.has(key)) sanitized = true;
    else if (seenKeys.has(key)) sanitized = true;
    seenKeys.add(key);
  }

  function single(key: string): string | null {
    const values = params.getAll(key);
    if (values.length === 0) return null;
    if (values.length > 1) {
      sanitized = true;
      return null;
    }
    return values[0] ?? null;
  }

  const rawSearch = single("search");
  if (rawSearch !== null) {
    const parsed = safeText(rawSearch, MAX_FILTER_LENGTH);
    if (parsed !== null) filters.search = parsed;
    else sanitized = true;
  }

  const rawProtocol = single("protocol");
  if (rawProtocol !== null) {
    const trimmed = rawProtocol.trim();
    if (VALID_PROTOCOL_SET.has(trimmed)) filters.protocol = trimmed;
    else sanitized = true;
  }

  const rawNetwork = single("network");
  if (rawNetwork !== null) {
    const parsed = safeText(rawNetwork, MAX_FILTER_LENGTH);
    if (parsed !== null) filters.network = parsed;
    else sanitized = true;
  }

  const rawSource = single("source");
  if (rawSource !== null) {
    const parsed = safeText(rawSource, MAX_FILTER_LENGTH);
    if (parsed !== null) filters.source = parsed;
    else sanitized = true;
  }

  const rawConnection = single("connection");
  if (rawConnection !== null) {
    const trimmed = rawConnection.trim();
    if (VALID_CONNECTION_SET.has(trimmed)) filters.connection = trimmed;
    else sanitized = true;
  }

  const rawEvidence = single("evidence");
  if (rawEvidence !== null) {
    const trimmed = rawEvidence.trim();
    if (VALID_EVIDENCE_SET.has(trimmed)) filters.evidence = trimmed;
    else sanitized = true;
  }

  const rawWatched = single("watched");
  if (rawWatched !== null) {
    const trimmed = rawWatched.trim();
    if (VALID_WATCHED_SET.has(trimmed)) filters.watched = trimmed;
    else sanitized = true;
  }

  const rawNode = single("node");
  if (rawNode !== null) {
    const parsed = safeText(rawNode, MAX_FILTER_LENGTH);
    if (parsed !== null) filters.node = parsed;
    else sanitized = true;
  }

  const rawHeard = single("heard");
  if (rawHeard !== null) {
    if (VALID_HEARD_SET.has(rawHeard)) filters.heard = rawHeard;
    else sanitized = true;
  }

  const rawSince = single("since");
  const rawUntil = single("until");
  if (rawSince !== null || rawUntil !== null) {
    if (rawSince !== null && rawUntil !== null) {
      try {
        const range = utcRange(rawSince, rawUntil);
        filters.since = range.since;
        filters.until = range.until;
        if (rawSince !== range.since || rawUntil !== range.until) {
          sanitized = true;
        }
      } catch {
        sanitized = true;
      }
    } else {
      sanitized = true;
    }
  }

  const rawKind = single("selected_kind");
  const rawSelected = single("selected");
  const rawTool = single("selected_page");
  if (rawKind !== null || rawSelected !== null) {
    const kind = rawKind?.trim() ?? "";
    const id =
      rawSelected !== null ? safeText(rawSelected, MAX_SELECTION_LENGTH) : null;
    if (VALID_SELECTION_KINDS.has(kind) && id !== null) {
      selection = {
        kind: kind as "node" | "link" | "packet",
        id,
      };
    } else {
      sanitized = true;
    }
  }
  if (rawTool !== null) {
    if (selection?.kind === "node" && Object.hasOwn(RADIO_TOOLS, rawTool))
      selection.tool = rawTool as RadioTool;
    else sanitized = true;
  }

  return {
    context: { filters, selection },
    sanitized,
  };
}

export function sanitizeWorkspaceFilters(
  filters: WorkspaceFilters,
): WorkspaceFilters {
  const clean = emptyFilters();
  const search = safeText(filters.search, MAX_FILTER_LENGTH);
  if (search !== null) clean.search = search;
  if (VALID_PROTOCOL_SET.has(filters.protocol.trim())) {
    clean.protocol = filters.protocol.trim();
  }
  const network = safeText(filters.network, MAX_FILTER_LENGTH);
  if (network !== null) clean.network = network;
  const source = safeText(filters.source, MAX_FILTER_LENGTH);
  if (source !== null) clean.source = source;
  if (VALID_CONNECTION_SET.has(filters.connection.trim())) {
    clean.connection = filters.connection.trim();
  }
  if (VALID_EVIDENCE_SET.has(filters.evidence.trim())) {
    clean.evidence = filters.evidence.trim();
  }
  if (VALID_WATCHED_SET.has(filters.watched.trim())) {
    clean.watched = filters.watched.trim();
  }
  const node = safeText(filters.node, MAX_FILTER_LENGTH);
  if (node !== null) clean.node = node;
  if (VALID_HEARD_SET.has(filters.heard)) clean.heard = filters.heard;
  if (filters.since.trim() && filters.until.trim()) {
    try {
      const range = utcRange(filters.since, filters.until);
      clean.since = range.since;
      clean.until = range.until;
    } catch {
      /* Omit invalid time bounds rather than emitting a broken query. */
    }
  }
  return clean;
}

/** The server knows every filter except the one that only hides radios here. */
export function workspaceApiQuery(filters: WorkspaceFilters): string {
  return workspaceQuery({ ...sanitizeWorkspaceFilters(filters), heard: "" });
}

export function toFilterDraft(filters: WorkspaceFilters): WorkspaceFilters {
  return {
    ...filters,
    since: toLocalInput(filters.since),
    until: toLocalInput(filters.until),
  };
}

export function serializeWorkspaceSearch(context: WorkspaceContext): string {
  const clean = sanitizeWorkspaceFilters(context.filters);
  const params = new URLSearchParams(workspaceQuery(clean));
  if (context.selection) {
    const id = safeText(context.selection.id, MAX_SELECTION_LENGTH);
    if (VALID_SELECTION_KINDS.has(context.selection.kind) && id !== null) {
      params.set("selected_kind", context.selection.kind);
      params.set("selected", id);
      if (context.selection.kind === "node" && context.selection.tool)
        params.set("selected_page", context.selection.tool);
    }
  }
  const encoded = params.toString();
  return encoded ? `?${encoded}` : "";
}

export function workspaceContextKey(context: WorkspaceContext): string {
  return serializeWorkspaceSearch(context);
}

export function workspaceHref(
  view: MeshView,
  context: WorkspaceContext,
): string {
  return `/${view}${serializeWorkspaceSearch(context)}`;
}

export function buildWorkspaceScene(
  data: Workspace | null,
  selected: string | null,
  showAllLinks: boolean | null,
  looks: ReadonlyMap<string, unknown> = new Map(),
  selectedLink: string | null = null,
  reporter: string | null = null,
  liveLinkAges = false,
  requestedNeighbors: ReadonlyMap<string, RequestedNeighbors> = new Map(),
  /** What the server sent. A filter here or the opened radio changes `data`. */
  loadedReports = data?.links.length ?? 0,
): Scene {
  const nodes: Scene["nodes"] =
    data?.nodes.flatMap((item) =>
      item.protocol === "meshtastic" || item.protocol === "meshcore"
        ? [
            {
              id: item.id,
              name: item.name,
              protocol: item.protocol,
              watched: item.watched,
              own: Boolean(item.own_source_id),
              look: looks.has(item.id),
              direct: item.heard_via === "direct",
              lastHeard: item.last_heard ? Date.parse(item.last_heard) : 0,
              freshness:
                item.freshness === "fresh" || item.freshness === "stale"
                  ? item.freshness
                  : "unknown",
              position: item.position
                ? {
                    longitude: item.position.longitude,
                    latitude: item.position.latitude,
                    precision_m: item.position.precision_m,
                    precision_bounds: item.position.precision_bounds,
                    freshness: item.position.freshness,
                  }
                : null,
            },
          ]
        : [],
    ) ?? [];
  const since = Date.parse(data?.range.since ?? "");
  const until = Date.parse(data?.range.until ?? "");
  const nativeIds = requestedNeighbors.size
    ? new Map(data?.nodes.map((item) => [item.id, item.native_id]))
    : null;
  const links: Scene["links"] =
    (reporter
      ? reportedConnections(data?.links ?? [], reporter)
      : data?.links
    )?.map((item) => {
      const reply = requestedNeighbors.get(item.receiver);
      const requestedNeighbor =
        reply !== undefined &&
        reply.at >= since &&
        reply.at < until &&
        Date.parse(item.observed_at) >= reply.at &&
        isReportedConnection(item, item.receiver) &&
        reply.heard.has(nativeIds?.get(item.transmitter) ?? "");
      return {
        id: item.id,
        transmitter: item.transmitter,
        receiver: item.receiver,
        evidence: item.evidence,
        snr_db: item.snr_db,
        observed_at: item.observed_at,
        freshness_seconds: requestedNeighbor
          ? (data?.freshness_thresholds.traceroute_seconds ??
            item.freshness_seconds)
          : item.freshness_seconds,
        requestedNeighbor,
      };
    }) ?? [];
  return {
    nodes,
    links,
    selected,
    selectedLink,
    showAllLinks,
    ...(data ? { linkReferenceTime: until, liveLinkAges } : {}),
    // Every connection that one radio reported is here, also in a cut answer.
    ...(data?.bounds.links_truncated && !reporter
      ? { reports: { loaded: loadedReports, total: data.bounds.total_links } }
      : {}),
    ...(reporter ? { focusedReporter: reporter } : {}),
  };
}

/** Describe server processing problems. An unreported measurement is not a problem. */
function processingIssues(snapshot: Snapshot): string[] {
  const issues: string[] = [];
  const unprocessed = snapshot.quarantined_work ?? 0;
  if (unprocessed > 0) {
    issues.push(
      `${unprocessed} ${unprocessed === 1 ? "record" : "records"} could not be processed.`,
    );
  }
  const daysAhead = snapshot.partition_days_ahead ?? null;
  if (daysAhead !== null && daysAhead < MIN_STORAGE_DAYS_AHEAD) {
    issues.push(
      `BunnyUI has prepared storage for only ${daysAhead} more ${daysAhead === 1 ? "day" : "days"}, and needs at least ${MIN_STORAGE_DAYS_AHEAD}.`,
    );
  }
  return issues;
}

export function summarizeCollectionHealth(
  snapshot: Snapshot | null,
): CollectionHealth {
  if (!snapshot) {
    return {
      kind: "checking",
      label: "Checking…",
      attentionCount: 0,
      activeCount: 0,
      disabledCount: 0,
      processingIssueCount: 0,
    };
  }
  const sources = summarizeSources(snapshot);
  const issues = processingIssues(snapshot);
  if (!issues.length) return sources;
  const processing = issues.join(" ");
  const summary = {
    ...sources,
    processing,
    processingIssueCount: issues.length,
  };
  // The label must keep identifying replay data and connections that need a look.
  if (sources.kind === "replay" || sources.attentionCount > 0) return summary;
  return { ...summary, kind: "attention", label: "Storage has a problem" };
}

function summarizeSources(snapshot: Snapshot): CollectionHealth {
  if (snapshot.fixture) {
    return {
      kind: "replay",
      label: "Demonstration",
      attentionCount: 0,
      activeCount: 0,
      disabledCount: 0,
      processingIssueCount: 0,
    };
  }
  // Unlisted sources can have any state, so a partial list never proves health.
  const partial = snapshot.bounds?.sources_truncated ?? false;
  if (!snapshot.sources.length && !partial) {
    return {
      kind: "empty",
      label: "Nothing connected yet",
      attentionCount: 0,
      activeCount: 0,
      disabledCount: 0,
      processingIssueCount: 0,
    };
  }
  let activeCount = 0;
  let disabledCount = 0;
  let attentionCount = 0;
  for (const source of snapshot.sources) {
    if (source.state === "disabled") disabledCount += 1;
    else if (HEALTHY_SOURCE_STATES.has(source.state)) activeCount += 1;
    else attentionCount += 1;
  }
  if (attentionCount > 0 || partial) {
    return {
      kind: "attention",
      label: attentionCount
        ? `${attentionCount} ${attentionCount === 1 ? "connection needs" : "connections need"} a look`
        : "Some connections are not listed",
      attentionCount,
      activeCount,
      disabledCount,
      processingIssueCount: 0,
    };
  }
  if (activeCount > 0) {
    return {
      kind: "collecting",
      label: "Working",
      attentionCount: 0,
      activeCount,
      disabledCount,
      processingIssueCount: 0,
    };
  }
  return {
    kind: "stopped",
    label: "Turned off",
    attentionCount: 0,
    activeCount: 0,
    disabledCount,
    processingIssueCount: 0,
  };
}
