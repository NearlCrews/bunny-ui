import type { Page, Route } from "@playwright/test";
import type {
  Conversation,
  Message,
  MessageSearchHit,
  MessageSearchInput,
  MessageSearchPage,
  ReplyPreview,
  UnsearchableChannel,
} from "../../contracts/foundation-client/types.gen";
import type { MessageService } from "./messages-mock";
import { problem } from "./rules-mock";

export interface RecordedSearch {
  method: string;
  url: string;
  body: MessageSearchInput;
}

/** Adds POST /api/v1/messages/search handling on top of MessageService. */
export class MessageSearchMock {
  requests: RecordedSearch[] = [];
  /** Optional one-shot response override (for example 503 search_timed_out). */
  nextSearch: ((route: Route) => Promise<void>) | null = null;
  retentionDays = 30;
  private service: MessageService;

  constructor(service: MessageService) {
    this.service = service;
  }

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/messages/search*", (route) =>
      this.handleSearch(route),
    );
  }

  private attachedPreview(
    all: readonly Message[],
    item: Message,
  ): ReplyPreview | null {
    if (item.reply_preview) return item.reply_preview;
    if (!item.reply_to) return null;
    const parent = all.find((other) => other.id === item.reply_to);
    if (!parent) return null;
    return {
      id: parent.id,
      sender: parent.sender,
      outgoing: parent.outgoing,
      at: parent.at,
      text: parent.text,
      text_state: parent.text_state,
    };
  }

  private async handleSearch(route: Route): Promise<void> {
    const request = route.request();
    const body = (request.postDataJSON() ?? {}) as MessageSearchInput;
    this.requests.push({
      method: request.method(),
      url: request.url(),
      body,
    });

    if (this.nextSearch) {
      const handler = this.nextSearch;
      this.nextSearch = null;
      return handler(route);
    }

    const query = (body.query ?? "").trim();
    const terms = query
      ? [...new Set(query.toLowerCase().split(/\s+/).filter(Boolean))]
      : [];
    if (terms.length > 8) {
      return problem(
        route,
        422,
        "invalid_search_query",
        "Use at most 8 search words.",
      );
    }
    if (
      !terms.length &&
      !body.conversation_id &&
      !body.sender_id &&
      !body.since &&
      !body.until
    ) {
      return problem(
        route,
        422,
        "invalid_search_query",
        "Enter search words or a filter.",
      );
    }

    const sinceMs = body.since ? Date.parse(body.since) : null;
    const untilMs = body.until ? Date.parse(body.until) : null;
    if (sinceMs !== null && untilMs !== null && sinceMs > untilMs) {
      return problem(
        route,
        422,
        "invalid_search_range",
        "Start date must be before end date.",
      );
    }

    const conversations = this.service.list.conversations;
    if (
      body.conversation_id &&
      !conversations.some((conv) => conv.id === body.conversation_id)
    ) {
      return problem(
        route,
        404,
        "conversation_not_found",
        "Conversation not found.",
      );
    }

    const scopedConversations = body.conversation_id
      ? conversations.filter((conv) => conv.id === body.conversation_id)
      : conversations;

    const unsearchable: UnsearchableChannel[] = scopedConversations
      .filter((conv) => conv.kind === "channel" && !conv.stores_text)
      .map((conv) => ({
        id: conv.id,
        network_id: conv.network_id,
        channel: conv.channel ?? "Unnamed channel",
        everyone: conv.everyone,
      }))
      .sort((a, b) => a.channel.localeCompare(b.channel));

    let missingTextCount = 0;
    const matched: Array<{
      conv: Conversation;
      item: Message;
      all: Message[];
    }> = [];

    for (const conv of scopedConversations) {
      const all = this.service.messages[conv.id] ?? [];
      for (const item of all) {
        if (item.tapback) continue;
        if (body.sender_id && item.sender.id !== body.sender_id) continue;
        const atMs = Date.parse(item.at);
        if (sinceMs !== null && atMs < sinceMs) continue;
        if (untilMs !== null && atMs > untilMs) continue;
        if (item.text_state !== "stored" || item.text === null) {
          missingTextCount += 1;
          continue;
        }
        const hay = item.text.toLowerCase();
        if (terms.every((term) => hay.includes(term))) {
          matched.push({ conv, item, all });
        }
      }
    }

    matched.sort(
      (a, b) =>
        Date.parse(b.item.at) - Date.parse(a.item.at) ||
        (b.item.id === a.item.id ? 0 : b.item.id < a.item.id ? -1 : 1),
    );

    const limit = Math.min(Math.max(body.limit ?? 25, 1), 50);
    let start = 0;
    if (body.before) {
      const index = matched.findIndex(({ item }) => item.id === body.before);
      start = index >= 0 ? index + 1 : matched.length;
    }

    const slice = matched.slice(start, start + limit);
    const hasMore = start + limit < matched.length;
    const hits: MessageSearchHit[] = slice.map(({ conv, item, all }) => ({
      conversation_id: conv.id,
      conversation_kind: conv.kind,
      conversation_channel: conv.channel,
      conversation_everyone: conv.everyone,
      conversation_nodes: conv.nodes,
      message: {
        ...item,
        reply_preview: this.attachedPreview(all, item),
        reactions: [],
      },
    }));

    const page: MessageSearchPage = {
      hits,
      next_before: hasMore ? (slice.at(-1)?.item.id ?? null) : null,
      retention_days: this.retentionDays,
      unsearchable_channels: unsearchable,
      unsearchable_channels_truncated: false,
      missing_text_count: Math.min(missingTextCount, 1000),
    };

    await route.fulfill({ json: page });
  }
}
