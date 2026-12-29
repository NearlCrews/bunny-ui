import { dateTime, formatDuration } from "../../shared/format";
import type { NodeData } from "../../shared/node-api";
import { roughDistance, type Units } from "../../shared/units";
import type { WorkspaceLink, WorkspaceNode } from "./types";

const BROADCAST_PATTERN = /^(?:!?ffffffff|0xffffffff|broadcast)$/i;

export interface ResolvedNodeDisplay {
  readonly name: string;
  readonly knownNode: WorkspaceNode | null;
  readonly isBroadcast: boolean;
  readonly isUnresolved: boolean;
}

export function resolveNodeDisplay(
  id: string | null | undefined,
  nodesById: ReadonlyMap<string, WorkspaceNode>,
  role: "sender" | "destination" | "node" = "node",
): ResolvedNodeDisplay {
  const trimmed = id?.trim() ?? "";
  if (!trimmed) {
    return {
      name:
        role === "destination"
          ? "Everyone, or not stated"
          : role === "sender"
            ? "Unknown sender"
            : "Unknown radio",
      knownNode: null,
      isBroadcast: false,
      isUnresolved: true,
    };
  }
  if (BROADCAST_PATTERN.test(trimmed)) {
    return {
      name: role === "destination" ? "Broadcast" : trimmed,
      knownNode: null,
      isBroadcast: role === "destination",
      isUnresolved: false,
    };
  }
  if (trimmed.startsWith("unresolved:")) {
    return {
      name:
        role === "destination"
          ? "Unknown destination"
          : role === "sender"
            ? "Unknown sender"
            : "Unknown radio",
      knownNode: null,
      isBroadcast: false,
      isUnresolved: true,
    };
  }
  const knownNode = nodesById.get(trimmed) ?? null;
  if (knownNode) {
    return {
      name: knownNode.name,
      knownNode,
      isBroadcast: false,
      isUnresolved: false,
    };
  }
  return {
    name: trimmed,
    knownNode: null,
    isBroadcast: false,
    isUnresolved: false,
  };
}

export function linkSampleLabel(link: WorkspaceLink): string {
  return `${link.known_signal_samples} known signal ${link.known_signal_samples === 1 ? "sample" : "samples"} of ${link.sample_count} independent evidence ${link.sample_count === 1 ? "sample" : "samples"}. Possibly cached repeats: ${link.possibly_cached_repeats ?? 0}.`;
}

export function linkFreshnessLimit(link: WorkspaceLink): string {
  return link.freshness_seconds == null
    ? "Freshness limit unknown"
    : `Freshness limit: ${formatDuration(link.freshness_seconds)}`;
}

export function telemetryTime(
  metric: Pick<NodeData["telemetry"][number], "received_at" | "age_unknown">,
): string {
  return metric.age_unknown || metric.received_at === null
    ? "Reported age unknown"
    : dateTime(metric.received_at);
}

export function freshnessLabel(value: string): string {
  return value === "fresh" ? "Recent" : value === "stale" ? "Stale" : "Unknown";
}

/** How far the real place can be from the shown one, as the radio reported it. */
export function positionExactness(
  position: NonNullable<WorkspaceNode["position"]>,
  units: Units,
): string {
  const { origin, precision_bits: bits, precision_m: meters } = position;
  if (origin === "operator_override") return "Set by hand";
  if (meters) return `Within about ${roughDistance(meters, units)}`;
  // A radio can share only the first digits of its position.
  return bits && bits < 32 ? "Only roughly known" : "Unknown";
}
