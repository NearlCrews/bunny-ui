import { ApiError, errorMessage } from "../../shared/api";
import type { Conversation } from "../../shared/messages-api";
import type {
  MessageSearchHit,
  UnsearchableChannel,
} from "../../shared/messages-search-api";
import { conversationTitle, nodeName } from "./labels";
import type { SearchDateRange } from "./session";

export const MAX_SEARCH_QUERY = 120;
export const MAX_SEARCH_TERMS = 8;

const DAY_MS = 86_400_000;
const RANGE_DAYS: Record<SearchDateRange, number> = {
  "1d": 1,
  "7d": 7,
  "30d": 30,
};

export interface HighlightSegment {
  readonly text: string;
  readonly hit: boolean;
}

export function splitSearchTerms(query: string): string[] {
  const seen = new Set<string>();
  const terms: string[] = [];
  for (const part of query.trim().split(/\s+/)) {
    if (!part) continue;
    const key = part.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    terms.push(part);
  }
  return terms;
}

/** Splits text into plain and matched segments without HTML interpolation. */
export function highlightSegments(
  text: string,
  terms: readonly string[],
): HighlightSegment[] {
  if (!text) return [];
  const clean = splitSearchTerms(terms.join(" ")).sort(
    (a, b) => b.length - a.length,
  );
  if (!clean.length) return [{ text, hit: false }];
  const escaped = clean.map((term) =>
    term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
  );
  const pattern = new RegExp(`(${escaped.join("|")})`, "gi");
  const segments: HighlightSegment[] = [];
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index ?? 0;
    if (start > cursor) {
      segments.push({ text: text.slice(cursor, start), hit: false });
    }
    segments.push({ text: match[0], hit: true });
    cursor = start + match[0].length;
  }
  if (cursor < text.length) {
    segments.push({ text: text.slice(cursor), hit: false });
  }
  return segments.length ? segments : [{ text, hit: false }];
}

export function dateRangeBounds(
  range: SearchDateRange,
  now: Date = new Date(),
): { since: string; until: string } {
  const until = new Date(now.valueOf());
  const since = new Date(until.valueOf() - RANGE_DAYS[range] * DAY_MS);
  return { since: since.toISOString(), until: until.toISOString() };
}

export function hitConversationTitle(hit: MessageSearchHit): string {
  if (hit.conversation_everyone) {
    return hit.conversation_channel
      ? `${hit.conversation_channel} (primary channel)`
      : "Primary channel";
  }
  if (hit.conversation_kind === "channel") {
    return hit.conversation_channel || "Unnamed channel";
  }
  const others = hit.conversation_nodes.filter((node) => !node.own);
  return (others.length ? others : hit.conversation_nodes)
    .map(nodeName)
    .join(" and ");
}

export function shortConversationTitle(
  conversation: Conversation | null,
): string {
  if (!conversation) return "this conversation";
  if (conversation.kind === "channel") {
    return conversation.channel || "this channel";
  }
  return conversationTitle(conversation);
}

export function channelDisplayName(channel: UnsearchableChannel): string {
  return channel.everyone
    ? `${channel.channel} (primary channel)`
    : channel.channel;
}

function joinNames(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;
}

export function unsearchableSummary(
  channelNames: readonly string[],
  truncated: boolean,
  missingTextCount: number,
): string {
  const hasChannels = channelNames.length > 0;
  const hasMissing = missingTextCount > 0;
  if (!hasChannels && !hasMissing) return "";

  const parts: string[] = [];
  if (hasChannels) {
    if (channelNames.length === 1 && !truncated) {
      parts.push(`${channelNames[0]} does not save message text`);
    } else {
      const names = truncated
        ? `${channelNames.join(", ")}, and other channels`
        : joinNames(channelNames);
      parts.push(`${names} do not save message text`);
    }
  }
  if (hasMissing) {
    const countText =
      missingTextCount >= 1000
        ? "1,000+"
        : missingTextCount.toLocaleString("en-US");
    parts.push(
      missingTextCount === 1
        ? "1 message has no saved text"
        : `${countText} messages have no saved text`,
    );
  }
  return `Not searched: ${parts.join(", and ")}.`;
}

export function searchErrorMessage(failure: unknown): string {
  if (failure instanceof ApiError) {
    if (failure.code === "invalid_search_query") {
      return "Enter at least one word, or choose a person, conversation, or date. Use up to 8 words.";
    }
    if (failure.code === "invalid_search_range") {
      return "The start date must be before the end date.";
    }
    if (failure.code === "search_timed_out") {
      return "Search took too long. Add more words, or narrow the person, conversation, or date.";
    }
  }
  return errorMessage(failure);
}
