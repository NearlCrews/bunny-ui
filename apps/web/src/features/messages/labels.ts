import { type LineStrength, lineStrength } from "../../rendering/link-signal";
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
import { REFUSALS, refusalDetail } from "./refusals";

type Labels = Readonly<Record<string, string>>;

export const nodeName = (node: MessageNode): string =>
  node.name || node.native_id;

/** What stands in the circle of a radio: its own short name, or else the start of its name. */
export const nodeMark = (node: MessageNode): string =>
  node.short_name ||
  (node.name ?? "")
    .split(/\s+/, 2)
    .map((word) => [...word][0])
    .join("") ||
  node.native_id.slice(-4);

/** The same radio always has the same color, and two radios can share one. */
export const nodeTone = (node: MessageNode): number =>
  Number.parseInt(node.native_id.slice(-4), 16) % 6 || 0;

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

/** What waits for this person, or nothing. Mentions of an own radio count as well. */
export const repliesLabel = ({ replies_to_you }: Conversation): string =>
  replies_to_you.count >= 100
    ? "100+ replies to you"
    : replies_to_you.count
      ? `${pluralize(replies_to_you.count, "reply", "replies")} to you`
      : "";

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

export const reasonLabel = (code: string): string =>
  REFUSALS[code] ?? "The radio cannot send this message now.";

export const deliveryLabel = (delivery: MessageDelivery): string =>
  deliveryLabels[delivery.state];

export function deliveryDetail(
  delivery: MessageDelivery,
  target = "The other radio",
  radio = "the radio",
): string {
  switch (delivery.state) {
    case "refused":
      return refusalDetail(delivery.reason);
    case "no_confirmation":
      return `${target} did not confirm within 2 minutes. It may still have arrived.`;
    case "unknown":
      return `The connection to ${radio} ended while the message was leaving. It may have been sent, so BunnyUI does not send it again.`;
    case "expired":
      return "No radio could send this message within 10 minutes. Edit it or send it again.";
    case "canceled":
      return "Removed before leaving the radio.";
    default:
      return "";
  }
}

export const deliveryFailed = (state: DeliveryState): boolean =>
  ["refused", "expired"].includes(state);

const missingText: Labels = {
  not_stored: "Text not saved",
  unavailable: "Text not received",
  deleted: "Text deleted",
  expired: "Text expired",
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

/** Each radio on the way sends a message anew, so a strength says nothing about the sender. */
export const RELAYED = "from the last radio that passed it on";

const decibels = (value: number): string =>
  `${value} dB`.replace("-", "\u2212");

export interface ReceivedSignal {
  readonly text: string;
  readonly strength: LineStrength;
  /** The strength is that of the last radio that passed the message on. */
  readonly relayed: boolean;
}

/**
 * How the best reception came in: the one with the fewest hops, and then the strongest one.
 * Only a radio that heard the message now measured a strength. MQTT never does.
 */
export function receivedSignal(
  receptions: Message["receptions"],
): ReceivedSignal {
  const [best] = receptions
    .filter((item) => item.ingest_class === "live" && !item.via_mqtt)
    .sort(
      (a, b) =>
        (a.hops_away ?? 99) - (b.hops_away ?? 99) ||
        (b.snr_db ?? -99) - (a.snr_db ?? -99),
    );
  if (!best) {
    const text = receptions.some((item) => item.via_mqtt) ? "MQTT" : "";
    return { text, strength: "unknown", relayed: false };
  }
  const { hops_away: hops, snr_db: snr } = best;
  const parts = [
    hops ? pluralize(hops, "hop") : "",
    snr === null ? "" : decibels(snr),
    hops === 0 ? "direct" : "",
  ];
  return {
    text: parts.filter(Boolean).join(" · "),
    strength: lineStrength(snr),
    relayed: Boolean(hops) && snr !== null,
  };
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
    item.snr_db === null ? "" : `SNR ${decibels(item.snr_db)}`,
    item.rssi_dbm === null ? "" : `RSSI ${decibels(item.rssi_dbm)}m`,
    item.hops_away && item.snr_db !== null ? RELAYED : "",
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
