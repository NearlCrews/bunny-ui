import { ApiError, errorMessage } from "../../shared/api";
import type { Conversation } from "../../shared/messages-api";
import type {
  MessageSearchHit,
  MessageSearchInput,
  MessageSearchPage,
  UnsearchableChannel,
} from "../../shared/messages-search-api";
import { conversationTitle } from "./labels";
import type { SearchDateRange } from "./session";

export const MAX_SEARCH_QUERY = 120;
export const SEARCH_PAGE_LIMIT = 25;
const REFRESH_PAGE_LIMIT = 50;

export async function fetchSearchPages(
  fetchPage: (
    input: MessageSearchInput,
    signal?: AbortSignal,
  ) => Promise<MessageSearchPage>,
  input: Omit<MessageSearchInput, "before" | "limit">,
  targetCount: number,
  signal?: AbortSignal,
): Promise<{ hits: MessageSearchHit[]; lastPage: MessageSearchPage } | null> {
  const goal = Math.max(SEARCH_PAGE_LIMIT, targetCount);
  const collected: MessageSearchHit[] = [];
  let before: string | null = null;
  let lastPage: MessageSearchPage | null = null;

  while (collected.length < goal) {
    const remaining = goal - collected.length;
    const limit = Math.min(
      REFRESH_PAGE_LIMIT,
      Math.max(SEARCH_PAGE_LIMIT, remaining),
    );
    const page = await fetchPage({ ...input, before, limit }, signal);
    if (signal?.aborted) return null;
    lastPage = page;
    collected.push(...page.hits);
    if (!page.next_before || page.next_before === before || !page.hits.length) {
      break;
    }
    before = page.next_before;
  }

  return lastPage ? { hits: collected, lastPage } : null;
}

const DAY_MS = 86_400_000;
const listFormat = new Intl.ListFormat("en-US", {
  style: "long",
  type: "conjunction",
});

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
  if (!terms.length) return [{ text, hit: false }];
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

/** Computes UTC bounds for a date preset. "1d" (Today) starts at local midnight. */
export function dateRangeBounds(
  range: SearchDateRange,
  now: Date = new Date(),
): { since: string; until: string } {
  const until = new Date(now.valueOf());
  const since =
    range === "1d"
      ? new Date(now.getFullYear(), now.getMonth(), now.getDate())
      : new Date(until.valueOf() - (range === "7d" ? 7 : 30) * DAY_MS);
  return { since: since.toISOString(), until: until.toISOString() };
}

const titleOf = (
  parts: Pick<Conversation, "kind" | "channel" | "everyone" | "nodes">,
): string => conversationTitle(parts as unknown as Conversation);

export function hitConversationTitle(hit: MessageSearchHit): string {
  return titleOf({
    kind: hit.conversation_kind,
    channel: hit.conversation_channel,
    everyone: hit.conversation_everyone,
    nodes: hit.conversation_nodes,
  });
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
  return titleOf({
    kind: "channel",
    channel: channel.channel,
    everyone: channel.everyone,
    nodes: [],
  });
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
        ? listFormat.format([...channelNames, "other channels"])
        : listFormat.format(channelNames);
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
