import { dateTime, pluralize } from "../../shared/format";
import type {
  Conversation,
  DecodingJob,
  DeliveryState,
  Message,
  MessageDelivery,
  MessageNode,
  MessagePreview,
} from "../../shared/messages-api";
import { ingestClassLabel } from "../../shared/record-labels";

type Labels = Readonly<Record<string, string>>;

export const nodeName = (node: MessageNode): string =>
  node.name || node.native_id;

/** A direct conversation is named after the node that is not one of the radios. */
export function conversationTitle(conversation: Conversation): string {
  if (conversation.everyone)
    return conversation.channel
      ? `${conversation.channel} (primary channel)`
      : "Primary channel";
  if (conversation.kind === "channel")
    return conversation.channel || "Unnamed channel";
  const others = conversation.nodes.filter((node) => !node.own);
  return (others.length ? others : conversation.nodes)
    .map(nodeName)
    .join(" and ");
}

/** The newest message in one line, without its kind or its state. */
export function previewLine({ kind, latest }: Conversation): string {
  if (!latest) return "No messages yet";
  const text = latest.text ?? textLabel(latest);
  if (latest.outgoing && latest.origin === "web") return `You: ${text}`;
  return kind === "direct" && !latest.outgoing
    ? text
    : `${nodeName(latest.sender)}: ${text}`;
}

/** Said before a person writes, because nothing takes a sent message back. */
export const readersLine = (
  conversation: Conversation,
  overMqtt = false,
): string =>
  conversation.kind === "channel"
    ? `Anyone on this channel can read this${overMqtt ? ", by radio and over MQTT" : ""}.`
    : `${conversationTitle(conversation)} and everyone who uses this BunnyUI, also with a phone app, can read this.`;

const deliveryLabels: Record<DeliveryState, string> = {
  waiting: "Waiting to be sent",
  dispatched: "Handed to radio",
  sent: "Sent",
  delivered: "Delivered",
  no_confirmation: "Sent, not confirmed",
  refused: "Not sent",
  unknown: "May have been sent",
  expired: "Not sent",
  canceled: "Canceled",
};

const deliveryExplanations: Partial<Record<DeliveryState, string>> = {
  no_confirmation:
    "The other radio did not confirm it. It may still have arrived.",
  unknown:
    "The connection to the radio ended while the message was leaving. It may have been sent, so BunnyUI does not send it again.",
  expired: "No radio could send it in time. You can write it again.",
};

/** Why a radio cannot send now, or why a message did not leave. */
const reasons: Labels = {
  source_disabled: "This radio is turned off in Connections.",
  no_verified_radio_session: "This radio is not connected.",
  radio_transmit_disabled_or_unknown:
    "Sending is turned off on this radio, or BunnyUI has not read that setting yet.",
  configured_hop_limit_unknown:
    "BunnyUI has not read the hop limit of this radio yet.",
  radio_channels_unknown:
    "BunnyUI has not read the channels of this radio yet.",
  radio_channel_missing: "This radio does not have the channel.",
  radio_channel_disabled: "The channel is not enabled on this radio.",
  command_target_not_found: "BunnyUI does not know this radio yet.",
  direct_key_unknown:
    "BunnyUI does not have the public key of this radio yet, so others could read the message.",
  identity_conflict:
    "This radio showed two different public keys. Choose the right one first.",
  message_path_mqtt_only:
    "This radio reaches you only over MQTT, and BunnyUI cannot send messages that way yet.",
  transmissions_paused: "Sending is paused in BunnyUI.",
};

export const reasonLabel = (code: string): string =>
  reasons[code] ?? "The radio cannot send this message now.";

export const deliveryLabel = (delivery: MessageDelivery): string =>
  deliveryLabels[delivery.state];

export function deliveryDetail(delivery: MessageDelivery): string {
  if (delivery.state === "refused")
    return (
      reasons[delivery.reason ?? ""] ??
      "The radio refused this message. Wait a moment, then send it again."
    );
  return deliveryExplanations[delivery.state] ?? "";
}

export const deliveryFailed = (state: DeliveryState): boolean =>
  ["refused", "unknown", "expired"].includes(state);

const missingText: Labels = {
  not_stored: "Text not saved",
  unavailable: "Text not received",
  deleted: "Text deleted",
  expired: "Text expired after 30 days",
};

export const textLabel = (
  message: Pick<MessagePreview, "text_state">,
): string => missingText[message.text_state] ?? "Text not available";

export const jobStates: Record<DecodingJob["state"], string> = {
  running: "Running",
  stopped: "Stopped",
  finished: "Finished",
  failed: "Failed",
};

const jobReasons: Labels = {
  channel_key_changed:
    "The channel password changed after this job started. Start a new job.",
  channel_key_unavailable:
    "BunnyUI could not open the saved channel password. Save it again.",
};

export const jobReason = (code: string): string =>
  jobReasons[code] ?? "The job could not continue.";

/** How much of its time range a job has examined. */
export function jobProgress(job: DecodingJob): number {
  if (job.state === "finished") return 100;
  const since = Date.parse(job.since);
  const share =
    (Date.parse(job.reached) - since) / (Date.parse(job.until) - since);
  return Math.floor(Math.min(Math.max(share, 0), 1) * 100);
}

export function receptionLine(
  item: Message["receptions"][number],
  includeTime = false,
): string {
  return [
    includeTime ? dateTime(item.received_at) : "",
    item.hops_away === null
      ? ""
      : item.hops_away === 0
        ? "direct"
        : pluralize(item.hops_away, "hop"),
    item.via_mqtt ? "over MQTT" : "",
    item.snr_db === null ? "" : `SNR ${item.snr_db} dB`,
    item.rssi_dbm === null ? "" : `RSSI ${item.rssi_dbm} dBm`,
    item.ingest_class === "live" ? "" : ingestClassLabel(item.ingest_class),
  ]
    .filter(Boolean)
    .join(", ");
}

export const CONFLICT_NOTE =
  "Another packet had the same sender and number, but different text. This is the first one that arrived.";

export function onEscape(close: () => void): (event: KeyboardEvent) => void {
  return (event) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    close();
  };
}

export function moveIndex(
  key: string,
  current: number,
  length: number,
  vertical = false,
): number {
  if (!length) return -1;
  if (key === "ArrowRight" || (vertical && key === "ArrowDown"))
    return current >= 0 ? (current + 1) % length : 0;
  if (key === "ArrowLeft" || (vertical && key === "ArrowUp"))
    return current >= 0 ? (current - 1 + length) % length : length - 1;
  if (key === "Home") return 0;
  if (key === "End") return length - 1;
  return -1;
}
