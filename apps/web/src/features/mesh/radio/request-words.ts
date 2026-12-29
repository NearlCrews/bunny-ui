import type { Command, CommandState } from "../../../shared/command-api";
import { operationLabel, requested } from "../../../shared/command-labels";
import { sentenceCase } from "../../../shared/format";
import type { RequestedNeighbors } from "../neighbor-evidence";

/** The radio is known only through an MQTT server, so asking it takes the same way. */
function online(rest: string): string {
  return `This radio reaches you only over MQTT, ${rest}`;
}

/** Why a radio cannot send, or cannot be asked. */
const REASONS: Partial<Record<string, string>> = {
  source_disabled: "Its connection is turned off.",
  no_verified_radio_session: "It is not connected now.",
  radio_transmit_disabled_or_unknown:
    "Sending is turned off in its settings, or BunnyUI has not read them yet.",
  configured_hop_limit_unknown: "BunnyUI has not read its settings yet.",
  radio_channels_unknown: "BunnyUI does not know its channels yet.",
  radio_channel_disabled: "It does not use this channel now.",
  no_command_radio_selected: online(
    "and BunnyUI is not allowed to ask over MQTT yet. To allow it, open the settings of your radio, then Advanced.",
  ),
  mqtt_command_path_unverified: online(
    "and your radio has no channel in common with it.",
  ),
  mqtt_configuration_unverified: online(
    "and BunnyUI has not read the MQTT settings of your radio yet.",
  ),
  radio_mqtt_disabled: online(
    "but MQTT is turned off on your radio. You can turn it on in the Meshtastic app.",
  ),
  mqtt_encryption_required: online(
    "but encryption for MQTT is turned off on your radio. You can turn it on in the Meshtastic app.",
  ),
  radio_ignores_mqtt: online(
    "but your radio is set to ignore MQTT. You can change that in the Meshtastic app.",
  ),
  mqtt_proxy_unavailable: online(
    "but your radio is not connected to its MQTT server now.",
  ),
  radio_mqtt_network_unverified: online(
    "but BunnyUI cannot tell if your radio has an internet connection.",
  ),
  mqtt_channel_uplink_downlink_required: online(
    "but no channel of your radio both sends and receives over MQTT. You can turn on uplink and downlink for a channel in the Meshtastic app.",
  ),
  meshcore_operation_unproven: "BunnyUI only listens to MeshCore radios.",
  no_connected_radio: "You have no connected radio in the same mesh.",
  target_is_radio: "A radio cannot ask itself.",
  different_network: "The two radios are not in the same mesh.",
  different_radio: "A different radio uses this connection now.",
  identity_conflict: "This radio shows two different keys.",
};

export function reasonWords(code: string | null | undefined): string {
  if (!code) return "";
  return (
    REASONS[code] ??
    (code.startsWith("mqtt_") ? REASONS.mqtt_command_path_unverified : null) ??
    "BunnyUI cannot say why. The reason code is under Advanced."
  );
}

const STATES: Record<CommandState, string> = {
  accepted: "Waiting to be sent.",
  queued: "Waiting to be sent.",
  dispatched: "Waiting for a reply.",
  broker_accepted: "The MQTT server received it. Waiting for a reply.",
  gateway_handled: "Another radio received it over MQTT. Waiting for a reply.",
  transmitted: "Sent. Waiting for a reply.",
  completed: "Answered.",
  no_response: "No reply in time. The radio may still be working.",
  rejected: "Not sent.",
  outcome_unknown:
    "It may or may not have been sent. BunnyUI does not send it again on its own.",
  expired: "Not sent in time.",
  canceled: "Canceled before it was sent.",
};

export function stateWords(command: Pick<Command, "state" | "reason">): string {
  const words = STATES[command.state];
  return command.state === "rejected" && command.reason
    ? `${words} ${reasonWords(command.reason)}`
    : words;
}

export const isWaiting = (state: CommandState): boolean =>
  state === "accepted" || state === "queued";

/** BunnyUI expects another change, so the page reads the request again. */
export const isUnderway = (state: CommandState): boolean =>
  isWaiting(state) ||
  state === "dispatched" ||
  state === "broker_accepted" ||
  state === "gateway_handled" ||
  state === "transmitted";

/** What was asked for, as the title of a row. */
export const requestTitle = (operation: string): string =>
  sentenceCase(requested[operation] ?? operationLabel(operation));

/** Firmware reports a relay that it could not identify as the broadcast ID. */
export const hopId = (id: number): string | null =>
  id === 0 || id === 0xffffffff ? null : `!${id.toString(16).padStart(8, "0")}`;

/** The strengths in the reported order. `null` stands for a value that was not known. */
export const signalList = (
  values: readonly (number | null)[] = [],
  mqtt: readonly boolean[] = [],
): string =>
  values
    .map((value, index) =>
      mqtt[index] ? "over MQTT" : value === null ? "unknown" : `${value} dB`,
    )
    .join(", ") || "Not reported";

/**
 * The newest page in front of the older ones that are already open. A page without
 * a request in common starts over, because something between them could be missing.
 */
export function mergeRequests(
  newest: readonly Command[],
  known: readonly Command[],
): { commands: Command[]; startsOver: boolean } {
  const fresh = new Set(newest.map((item) => item.request.id));
  const older = known.filter((item) => !fresh.has(item.request.id));
  const startsOver = older.length === known.length;
  return {
    commands: startsOver ? [...newest] : [...newest, ...older],
    startsOver,
  };
}

/** Use the latest completed reply, including an empty report that replaces an earlier one. */
export function newestNeighborReply(
  commands: readonly Command[],
): RequestedNeighbors | null {
  let newest: RequestedNeighbors | null = null;
  for (const command of commands) {
    if (
      command.request.operation !== "request_neighbor_info" ||
      command.state !== "completed"
    )
      continue;
    for (const reply of command.evidence ?? []) {
      const neighbors = reply.answer?.neighbors;
      const at = Date.parse(reply.observed_at);
      if (
        reply.kind !== "reply" ||
        !neighbors ||
        !Number.isFinite(at) ||
        (newest && at <= newest.at)
      )
        continue;
      const heard = new Set<string>();
      for (const neighbor of neighbors) {
        const id = hopId(neighbor.native_id);
        if (id && neighbor.snr_db !== 0) heard.add(id);
      }
      newest = { at, heard };
    }
  }
  return newest;
}
