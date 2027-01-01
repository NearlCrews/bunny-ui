import { getContext, setContext } from "svelte";
import { formatDuration } from "../../shared/format";
import type {
  DeliveryEvidence,
  DeliveryState,
  MessageReaction,
} from "../../shared/messages-api";
import { receptionLine } from "./labels";
import { inconclusiveDetail, refusalDetail } from "./refusals";

export type DeliveryTone = "neutral" | "attention" | "danger";

export interface DeliveryViewContext {
  readonly kind: "channel" | "direct";
  readonly target: string;
  readonly canSend: boolean;
  readonly now: Date;
  radioName(sourceId: string): string;
  gatewayName?(nativeId: string): string | undefined;
  onretry?: (message: MessageReaction, mode: "safe" | "duplicate") => void;
}

export interface TraceStep {
  at: string | null;
  title: string;
  detail?: string;
  code?: string;
  tone?: DeliveryTone;
}

const DELIVERY_CONTEXT_KEY = Symbol("messages-delivery-context");

export const setDeliveryContext = (context: DeliveryViewContext): void => {
  setContext(DELIVERY_CONTEXT_KEY, context);
};

export const getDeliveryContext = (): DeliveryViewContext | undefined =>
  getContext<DeliveryViewContext | undefined>(DELIVERY_CONTEXT_KEY);

export function deliveryTone(state: DeliveryState): DeliveryTone {
  if (state === "refused" || state === "expired") return "danger";
  if (state === "no_confirmation" || state === "unknown") return "attention";
  return "neutral";
}

function pacingSentence(earliest: string | null, now: Date): string {
  if (!earliest) return "Ready to send next.";
  const seconds = Math.ceil((Date.parse(earliest) - now.valueOf()) / 1000);
  if (!Number.isFinite(seconds) || seconds <= 0) return "Ready to send next.";
  const rounded = seconds >= 60 ? Math.round(seconds / 60) * 60 : seconds;
  return `Leaves in about ${formatDuration(rounded)}.`;
}

function heardSources(
  message: MessageReaction,
  context: Pick<DeliveryViewContext, "radioName">,
): string[] {
  const names: string[] = [];
  for (const item of message.receptions) {
    if (
      item.via_mqtt ||
      (item.ingest_class !== "live" && item.ingest_class !== "delayed")
    )
      continue;
    const name = item.source_name || context.radioName(item.source_id);
    if (name && !names.includes(name)) names.push(name);
  }
  return names;
}

/** Short plain explanation placed beneath an outgoing message's status line. */
export function deliveryNote(
  message: MessageReaction,
  context: Pick<DeliveryViewContext, "kind" | "target" | "now" | "radioName">,
): string {
  const { delivery } = message;
  if (!delivery) return "";
  const radio = context.radioName(delivery.source_id);
  const settled =
    delivery.response_deadline !== null &&
    Date.parse(delivery.response_deadline) <= context.now.valueOf();
  switch (delivery.state) {
    case "waiting":
      return pacingSentence(delivery.earliest_send_at, context.now);
    case "dispatched":
      return settled && context.kind === "channel"
        ? `${radio} has the message. No other radio reported hearing it, so BunnyUI cannot tell whether it went out.`
        : `Handed to ${radio}. Waiting for confirmation that it left the radio.`;
    case "sent": {
      if (context.kind === "direct")
        return `Waiting for confirmation from ${context.target}.`;
      const sources = heardSources(message, context);
      return sources.length
        ? `Heard by ${sources.join(", ")}. Channels do not confirm delivery.`
        : "Channels do not confirm delivery.";
    }
    case "delivered":
      return "";
    case "no_confirmation":
      return `${context.target} did not confirm within 2 minutes. It may still have arrived.`;
    case "refused":
      return refusalDetail(delivery.reason);
    case "unknown":
      return `The connection to ${radio} ended while the message was leaving. It may have been sent, so BunnyUI does not send it again.`;
    case "expired":
      return "No radio could send this message within 10 minutes. Edit it or send it again.";
    case "canceled":
      return "Removed before leaving the radio.";
  }
}

const isInconclusive = (code: string | null): boolean =>
  code === "max_retransmit" || code === "timeout";

function evidenceStep(
  item: DeliveryEvidence,
  context: Pick<DeliveryViewContext, "target" | "radioName" | "gatewayName">,
): TraceStep {
  const source = item.source_name || context.radioName(item.source_id);
  const gateway =
    item.gateway_name ||
    (item.gateway_id
      ? (context.gatewayName?.(item.gateway_id) ?? item.gateway_id)
      : null);
  switch (item.kind) {
    case "broker_ack":
      return { at: item.at, title: "Accepted by MQTT broker", detail: source };
    case "broker_copy":
      return {
        at: item.at,
        title: `Heard by ${gateway ?? source}`,
        detail: item.via_mqtt
          ? "Reported over MQTT."
          : "Reported by another gateway over the air.",
      };
    case "transmit_report":
      return {
        at: item.at,
        title: `Sent by ${source}`,
        detail: "The radio reported transmitting the packet.",
      };
    case "routing_ack":
      return item.self_origin
        ? {
            at: item.at,
            title: `Sent by ${source}`,
            detail: "The radio acknowledged handling the packet.",
          }
        : {
            at: item.at,
            title: `Confirmed by ${context.target}`,
            detail: `Acknowledgment heard by ${source}.`,
          };
    case "routing_error":
      return isInconclusive(item.error_code)
        ? {
            at: item.at,
            title: "Radio stopped retrying",
            detail: inconclusiveDetail(item.error_code),
            code: item.error_code ?? undefined,
            tone: "attention",
          }
        : {
            at: item.at,
            title: "Refused by radio",
            detail: refusalDetail(item.error_code),
            code: item.error_code ?? undefined,
            tone: "danger",
          };
  }
}

/** Build chronological What happened steps from delivery timestamps, evidence, and receptions. */
export function buildDeliveryTrace(
  message: MessageReaction,
  context: Pick<
    DeliveryViewContext,
    "kind" | "target" | "now" | "radioName" | "gatewayName"
  >,
): TraceStep[] {
  const { delivery } = message;
  if (!delivery) return [];
  const radio = context.radioName(delivery.source_id);
  const steps: TraceStep[] = [
    { at: delivery.queued_at, title: "Queued in BunnyUI" },
  ];

  if (delivery.state === "waiting" && delivery.earliest_send_at) {
    steps.push({
      at: delivery.earliest_send_at,
      title: "Waiting for radio pacing",
      detail: pacingSentence(delivery.earliest_send_at, context.now),
    });
  }

  if (delivery.dispatched_at) {
    const packet =
      message.packet_id !== null
        ? `Packet 0x${message.packet_id.toString(16).padStart(8, "0")}`
        : undefined;
    steps.push({
      at: delivery.dispatched_at,
      title: `Handed to ${radio}`,
      detail: packet,
    });
  }

  const timedEvents: Array<{ at: string; step: TraceStep }> = [];
  let hasRefusalEvidence = false;
  for (const item of delivery.evidence) {
    const step = evidenceStep(item, context);
    if (item.kind === "routing_error" && !isInconclusive(item.error_code))
      hasRefusalEvidence = true;
    timedEvents.push({ at: item.at, step });
  }
  for (const item of message.receptions) {
    if (
      item.via_mqtt ||
      (item.ingest_class !== "live" && item.ingest_class !== "delayed")
    )
      continue;
    timedEvents.push({
      at: item.received_at,
      step: {
        at: item.received_at,
        title: `Heard by ${item.source_name || context.radioName(item.source_id)}`,
        detail: receptionLine(item) || undefined,
      },
    });
  }
  timedEvents.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  for (const entry of timedEvents) steps.push(entry.step);

  const settled =
    delivery.response_deadline !== null &&
    Date.parse(delivery.response_deadline) <= context.now.valueOf();

  if (delivery.state === "dispatched" && settled) {
    steps.push({
      at: delivery.response_deadline,
      title: "Confirmation window ended",
      detail:
        context.kind === "channel"
          ? `${radio} has the message. No other radio reported hearing it, so BunnyUI cannot tell whether it went out.`
          : "No transmission or delivery confirmation arrived before the window closed.",
      tone: "neutral",
    });
  } else if (delivery.state === "no_confirmation") {
    steps.push({
      at: delivery.response_deadline ?? delivery.changed_at,
      title: "Confirmation window ended",
      detail: `${context.target} did not confirm within 2 minutes. It may still have arrived.`,
      tone: "attention",
    });
  } else if (delivery.state === "refused" && !hasRefusalEvidence) {
    steps.push({
      at: delivery.changed_at,
      title: delivery.dispatched_at
        ? "Refused by radio"
        : "Not sent before dispatch",
      detail: refusalDetail(delivery.reason),
      code: delivery.reason ?? undefined,
      tone: "danger",
    });
  } else if (delivery.state === "expired") {
    steps.push({
      at: delivery.changed_at,
      title: "Expired in queue",
      detail:
        "No radio could send this message within 10 minutes. Edit it or send it again.",
      tone: "danger",
    });
  } else if (delivery.state === "canceled") {
    steps.push({
      at: delivery.changed_at,
      title: "Canceled before leaving",
      detail: "Removed before leaving the radio.",
      tone: "neutral",
    });
  } else if (delivery.state === "unknown") {
    steps.push({
      at: delivery.changed_at,
      title: "Connection lost while sending",
      detail: `The connection to ${radio} ended while the message was leaving. It may have been sent, so BunnyUI does not send it again.`,
      tone: "attention",
    });
  }

  return steps;
}
