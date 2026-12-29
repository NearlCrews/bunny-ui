import type { MeshCoreSource } from "../../shared/meshcore-sources-api";
import type { SourceItem } from "./source-item";

export interface SourceState {
  label: string;
  text: string;
}

const RETRY = "BunnyUI tries again by itself. The numbers below are older.";
const STATES: Record<string, SourceState> = {
  connecting: {
    label: "Connecting",
    text: "BunnyUI has not checked yet which radio this is.",
  },
  handshake: {
    label: "Checking the radio",
    text: "Something answered. BunnyUI is checking its identity and its firmware.",
  },
  disconnected: { label: "Not connected", text: RETRY },
  upstream_unavailable: {
    label: "The radio does not answer",
    text: `${RETRY} An open connection does not prove that the radio is there.`,
  },
  reconnecting: { label: "Connecting again", text: RETRY },
  contended: {
    label: "The connection keeps ending",
    text: "Another app may be using the radio. BunnyUI waits before it tries again.",
  },
  capacity_wait: {
    label: "Waiting",
    text: "Other connections come first.",
  },
  failed: {
    label: "Needs attention",
    text: "BunnyUI cannot use this connection. The details say why.",
  },
};
STATES.verifying = STATES.handshake as SourceState;

/** What a report about a working connection adds. */
const REASONS: Record<string, string> = {
  radio_probe_pending:
    "BunnyUI is checking the radio. What arrives in the meantime does not count as live.",
  radio_time_untrusted:
    "The times that the radio reports cannot be right, so its reports do not count as live.",
  transport_slow: "The connection is slow.",
  observation_buffer_limited: "Some reports were dropped.",
  contact_catalog_unavailable: "Its list of contacts could not be read.",
  contact_catalog_interrupted: "Its list of contacts ended early.",
  contact_catalog_partial: "Its list of contacts is not complete.",
  packet_log_invalid: "Some lines could not be read and are left out.",
};

const isMismatch = ({ health }: SourceItem["source"]): boolean =>
  health?.state === "identity_mismatch" ||
  health?.code === "radio_identity_mismatch";
const UNKNOWN = new Set(["unknown", "stopped", "disabled"]);
const isSilent = ({ health }: SourceItem["source"]): boolean =>
  !health?.state ||
  UNKNOWN.has(health.state) ||
  health.code === "collector_heartbeat_missing";
const WORKING = new Set(["connected", "limited", "subscribed"]);

/** A repeater can answer although its packet log stays empty or unreadable. */
export function isLogUnconfirmed(source: MeshCoreSource): boolean {
  const { settings, health } = source;
  return (
    settings.source_type === "repeater_log" &&
    Boolean(settings.enabled) &&
    !isMismatch(source) &&
    !isSilent(source) &&
    WORKING.has(health?.state ?? "") &&
    (health?.code === "packet_log_unobserved" ||
      !((health?.traffic_received ?? 0) > 0))
  );
}

function hears(item: SourceItem): string {
  if (item.kind === "server")
    return item.source.health?.received
      ? "BunnyUI gets what the server sends for your topics."
      : "The server sent nothing yet. If that lasts, check the topics.";
  if (item.kind === "meshtastic")
    return "The radio answers. A quiet mesh is no sign of a problem.";
  switch (item.source.settings.source_type) {
    case "repeater_status":
      return "This repeater reports only its own health, and no packets.";
    case "repeater_log":
      return "BunnyUI reads the packet log of the repeater. The log has no signal values.";
    default:
      return "BunnyUI hears what this radio hears, which is a part of the mesh.";
  }
}

/** The state of a connection, without a claim that nobody checked. */
export function sourceState(item: SourceItem): SourceState {
  const { source } = item;
  const { health } = source;
  if (!source.settings.enabled)
    return {
      label: "Turned off",
      text: "BunnyUI is not listening here.",
    };
  if (isMismatch(source))
    return {
      label: "Another radio answered",
      text: `Its ${item.kind === "meshcore" ? "public key" : "ID"} is not the expected one, so BunnyUI does not listen to it.`,
    };
  if (isSilent(source))
    return {
      label: "Unknown",
      text: "The part of BunnyUI that listens is not responding. The numbers below may be old.",
    };
  const state = health?.state ?? "";
  if (item.kind === "meshcore" && isLogUnconfirmed(item.source))
    return {
      label: "Connected, no packets yet",
      text:
        health?.code === "packet_log_invalid"
          ? "The repeater answers, but BunnyUI cannot read the lines of its packet log."
          : "The repeater answers, but its packet log shows nothing. Turn on the packet log of the repeater.",
    };
  if (WORKING.has(state)) {
    const limited = state === "limited";
    const reason =
      REASONS[health?.code ?? ""] ??
      (health?.radio_time_untrusted
        ? REASONS.radio_time_untrusted
        : health?.probe_coverage_limited
          ? REASONS.radio_probe_pending
          : limited
            ? "Some reports may be missing."
            : "");
    return {
      label: limited ? "Connected, with limits" : "Connected",
      text: [hears(item), reason].filter(Boolean).join(" "),
    };
  }
  return (
    STATES[state] ?? {
      label: "Unknown",
      text: "BunnyUI does not know the state of this connection.",
    }
  );
}
