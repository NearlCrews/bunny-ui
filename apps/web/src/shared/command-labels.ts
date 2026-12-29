import type { CommandSubmitInput } from "../../../../contracts/foundation-client/types.gen";
import { sentenceCase } from "./format";

export const operations: ReadonlyArray<{
  value: CommandSubmitInput["operation"];
  label: string;
}> = [
  { value: "traceroute", label: "Traceroute" },
  { value: "request_node_info", label: "Request node info" },
  { value: "request_position", label: "Request position" },
  {
    value: "request_telemetry",
    label: "Request telemetry",
  },
  { value: "request_neighbor_info", label: "Request neighbor info" },
];

/** What a request asks another radio for. */
export const requested: Partial<Record<string, string>> = {
  traceroute: "the route to it",
  request_node_info: "its name",
  request_position: "its position",
  request_telemetry: "its battery and readings",
  request_neighbor_info: "the radios that it hears",
};

/** A rule or a connected app sends these. They are not offered as diagnostics. */
const channelMessages: Partial<Record<string, string>> = {
  channel_tapback: "Emoji reaction",
  channel_reply: "Channel reply",
  channel_text: "Channel message",
};

export const operationLabel = (value: string): string =>
  operations.find((item) => item.value === value)?.label ??
  channelMessages[value] ??
  (value === "direct_text" ? "Direct message" : undefined) ??
  value;

const states: Partial<Record<string, string>> = {
  no_response: "No reply",
  outcome_unknown: "May have been sent",
};

export const stateLabel = (state: string): string =>
  states[state] ?? sentenceCase(state);

/** Nobody acknowledges a channel message, so silence is its ordinary result. */
export function outcomeLabel(state: string, operation: string | null): string {
  return state === "no_response" && operation && channelMessages[operation]
    ? "Sent, no delivery confirmation"
    : stateLabel(state);
}
