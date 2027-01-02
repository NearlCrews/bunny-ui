import type { Page, Route } from "@playwright/test";
import type {
  Conversation,
  ConversationList,
  DecodingJob,
  Message,
  MessageDelivery,
  MessageNode,
  MessagePage,
  MessageSenders,
  RepliesToYou,
  ReplyPreview,
} from "../../contracts/foundation-client/types.gen";
import { problem } from "./rules-mock";

export const CHANNEL = "00000000-0000-7000-8000-0000000000c1";
export const DIRECT = "00000000-0000-7000-8000-0000000000d1";
const NETWORK = "fictional-network";
const MINUTE = 60_000;
const START = Date.UTC(2026, 11, 24, 12);
const at = (minute: number): string =>
  new Date(START + minute * MINUTE).toISOString();

const node = (id: string, name: string, own = false): MessageNode => ({
  id,
  name,
  short_name: null,
  native_id: `!${id.padEnd(8, "0").slice(0, 8)}`,
  own,
});
export const ridge = node("aaaa0001", "Fictional Ridge");
export const valley = node("aaaa0002", "Fictional Valley");
export const radio = node("bbbb0001", "Fictional radio", true);

export const delivery = (
  changes: Partial<MessageDelivery> = {},
): MessageDelivery => ({
  command_id: "command-1",
  source_id: "fictional-radio",
  state: "waiting",
  reason: null,
  changed_at: at(0),
  queued_at: at(0),
  earliest_send_at: null,
  dispatched_at: null,
  response_deadline: null,
  can_cancel: changes.state === undefined || changes.state === "waiting",
  evidence: [],
  ...changes,
});

export const message = (
  sequence: number,
  changes: Partial<Message> = {},
): Message => ({
  id: `message-${sequence}`,
  sequence,
  at: at(sequence),
  sender: ridge,
  outgoing: false,
  origin: "radio",
  text: `Fictional report ${sequence}`,
  text_state: "stored",
  verified: false,
  conflicting: false,
  tapback: false,
  answers_packet: false,
  to_you: false,
  reply_to: null,
  packet_id: 1_000 + sequence,
  reply_preview: null,
  reactions: [],
  delivery: null,
  decoding: null,
  receptions: [
    {
      source_id: "fictional-radio",
      source_name: "Fictional radio",
      received_at: at(sequence),
      hops_away: 1,
      via_mqtt: false,
      snr_db: 5.5,
      rssi_dbm: -90,
      ingest_class: "live",
    },
  ],
  ...changes,
});

const NO_REPLIES: RepliesToYou = {
  count: 0,
  next_id: null,
  next_sequence: null,
  reviewed_sequence: 0,
};

const conversation = (changes: Partial<Conversation>): Conversation => ({
  id: CHANNEL,
  kind: "channel",
  channel: "Fictional trail",
  network_id: NETWORK,
  nodes: [],
  everyone: false,
  latest_at: at(60),
  latest: null,
  read_sequence: 0,
  revision: 1,
  stores_text: true,
  unread: 0,
  latest_sequence: 0,
  peer_wrote_last: false,
  replies_to_you: NO_REPLIES,
  ...changes,
});

export const job: DecodingJob = {
  id: "job-1",
  channel_id: "channel-key",
  channel_name: "Fictional trail",
  network_id: NETWORK,
  key_revision: 1,
  state: "running",
  code: null,
  since: at(-1000),
  until: at(0),
  reached: at(-500),
  examined: 40,
  decoded: 12,
  messages: 3,
  created_at: at(0),
  ended_at: null,
};

/** A small message service in the page's network layer. */
export class MessageService {
  list: ConversationList = {
    policies: [
      {
        network_id: NETWORK,
        network_name: "Fictional network",
        store_direct: true,
        revision: 1,
      },
    ],
    radios: [
      {
        source_id: "fictional-radio",
        network_id: NETWORK,
        name: "Fictional radio",
      },
    ],
    conversations: [
      conversation({ unread: 2, read_sequence: 58 }),
      conversation({
        id: DIRECT,
        kind: "direct",
        channel: null,
        nodes: [radio, ridge],
      }),
    ],
    truncated: false,
    unread_total: 0,
    max_sequence: 0,
    next_before: null,
  };
  messages: Record<string, Message[]> = {
    [CHANNEL]: Array.from({ length: 60 }, (_, index) => message(index + 1)),
    [DIRECT]: [message(1, { verified: true })],
  };
  senders: MessageSenders = {
    epoch: "fictional-epoch",
    max_bytes: 200,
    paused: false,
    senders: [
      {
        source_id: "fictional-radio",
        name: "Fictional radio",
        physical_id: radio.native_id,
        ready: true,
        reason: null,
        channel_index: 0,
        over_mqtt: false,
      },
    ],
  };
  jobs: DecodingJob[] = [];
  /** How far the replies of a conversation were reviewed. Without an entry, none waits. */
  reviewed: Record<string, number> = {};
  /** Every write, in order, with its idempotency key. */
  writes: Array<{ call: string; body: unknown; key: string | undefined }> = [];
  /** Replaces the answer to the next request to send. */
  nextSend: ((route: Route) => Promise<void>) | null = null;
  /** Replaces the answer to the next request to change the storage of a channel. */
  nextStorage: ((route: Route) => Promise<void>) | null = null;
  /** Holds each page of earlier messages until it resolves. */
  holdEarlier: Promise<void> | null = null;
  /** How many pages of earlier messages were requested. */
  earlierReads = 0;
  /** Counts of read requests for reload-gating assertions. */
  conversationReads = 0;
  pageReads = 0;
  senderReads = 0;
  /** Optional page size cap for conversation list pagination tests. */
  conversationPageSize = 500;
  /** Holds each answer to a read position until it resolves. */
  holdRead: Promise<void> | null = null;

  async install(page: Page): Promise<void> {
    await page.route(
      (url) => url.pathname === "/api/v1/conversations",
      (route) => {
        if (route.request().method() === "POST") return this.open(route);
        this.conversationReads += 1;
        return route.fulfill({ json: this.listed(route) });
      },
    );
    await page.route(
      (url) => url.pathname === "/api/v1/conversations/read",
      (route) => {
        this.record(route, "mark all read");
        return this.markAllRead(route);
      },
    );
    await page.route("**/api/v1/conversations/*/messages*", (route) => {
      if (route.request().method() === "POST") return this.send(route);
      this.pageReads += 1;
      return this.page(route);
    });
    await page.route("**/api/v1/conversations/*/senders", (route) => {
      this.senderReads += 1;
      return route.fulfill({ json: this.senders });
    });
    await page.route("**/api/v1/conversations/*/read", (route) => {
      this.record(route, "read");
      return this.read(route);
    });
    await page.route("**/api/v1/conversations/*/storage", (route) => {
      this.record(route, "storage");
      if (this.nextStorage) {
        const answer = this.nextStorage;
        this.nextStorage = null;
        return answer(route);
      }
      const { stores_text, revision } = route.request().postDataJSON();
      return route.fulfill({
        json: this.change(this.id(route), {
          stores_text,
          revision: revision + 1,
        }),
      });
    });
    await page.route("**/api/v1/conversations/*/text", (route) => {
      this.record(route, "delete conversation");
      this.erase(this.id(route));
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/v1/messages/*/text", (route) => {
      this.record(route, "delete message");
      this.erase(undefined, this.id(route));
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/v1/message-text", (route) => {
      this.record(route, "delete all");
      this.erase();
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/v1/message-policies/*", (route) => {
      this.record(route, "policy");
      const { store_direct, revision } = route.request().postDataJSON();
      const [policy] = this.list.policies;
      if (!policy) return problem(route, 404, "network_not_found", "None.");
      const next = { ...policy, store_direct, revision: revision + 1 };
      this.list = { ...this.list, policies: [next] };
      return route.fulfill({ json: next });
    });
    await page.route("**/api/v1/commands/*/cancel", (route) => {
      this.record(route, "cancel");
      const commandId = this.id(route);
      for (const items of Object.values(this.messages))
        for (const item of items)
          if (
            item.delivery?.state === "waiting" &&
            item.delivery.command_id === commandId
          )
            item.delivery = {
              ...item.delivery,
              state: "canceled",
              can_cancel: false,
            };
      return route.fulfill({ json: {} });
    });
    await page.route("**/api/v1/decoding-jobs", (route) => {
      if (route.request().method() !== "POST")
        return route.fulfill({ json: { jobs: this.jobs } });
      this.record(route, "decode");
      this.jobs = [job];
      return route.fulfill({ status: 202, json: job });
    });
    await page.route("**/api/v1/decoding-jobs/*/*", (route) => {
      const action = route.request().url().split("/").at(-1) ?? "";
      this.record(route, `${action} job`);
      const next: DecodingJob = {
        ...(this.jobs.find((item) => item.id === this.id(route)) ?? job),
        state: action === "stop" ? "stopped" : "running",
      };
      this.jobs = this.jobs.map((item) => (item.id === next.id ? next : item));
      return route.fulfill({ json: next });
    });
    await page.route("**/api/v1/networks/*/channels", (route) =>
      route.fulfill({
        json: [
          {
            id: "channel-key",
            network_id: NETWORK,
            name: "Fictional trail",
            key_set: true,
            revision: 1,
          },
        ],
      }),
    );
  }

  /** The text of each message that was sent, with its request key. */
  sent(): Array<{ text: string; key: string | undefined }> {
    return this.writes
      .filter((write) => write.call === "send")
      .map((write) => ({
        text: (write.body as { text: string }).text,
        key: write.key,
      }));
  }

  /** Add a message that a radio of another person sent. */
  receive(id: string): void {
    const items = this.messages[id] ?? [];
    this.messages[id] = [...items, message((items.at(-1)?.sequence ?? 0) + 1)];
    const position =
      this.list.conversations.find((item) => item.id === id)?.read_sequence ??
      0;
    this.change(id, { unread: this.after(id, position) });
  }

  /** Delete text as another administrator does, without this page. */
  erase(conversationId?: string, messageId?: string): void {
    for (const [id, items] of Object.entries(this.messages))
      if (!conversationId || conversationId === id)
        this.messages[id] = items.map((item) =>
          item.text !== null && (!messageId || messageId === item.id)
            ? { ...item, text: null, text_state: "deleted" }
            : item,
        );
  }

  private after(id: string, position: number): number {
    return (this.messages[id] ?? []).filter(
      (item) => !item.outgoing && !item.tapback && item.sequence > position,
    ).length;
  }

  /** A conversation with what the service derives from its messages. */
  private derived(entry: Conversation): Conversation {
    const sequences = (this.messages[entry.id] ?? [])
      .filter((item) => !item.tapback)
      .map((item) => item.sequence);
    return {
      ...entry,
      latest_sequence: Math.max(0, ...sequences),
      replies_to_you: this.replies(entry),
    };
  }

  /** Received messages that answer an own message and were not reviewed, from the oldest. */
  private replies({ id, replies_to_you }: Conversation): RepliesToYou {
    const reviewed = this.reviewed[id];
    if (reviewed === undefined) return replies_to_you;
    const items = this.messages[id] ?? [];
    const waiting = items.filter(
      (item) =>
        !item.outgoing &&
        !item.tapback &&
        item.sequence > reviewed &&
        items.find((other) => other.id === item.reply_to)?.outgoing,
    );
    return {
      count: waiting.length,
      next_id: waiting[0]?.id ?? null,
      next_sequence: waiting[0]?.sequence ?? null,
      reviewed_sequence: reviewed,
    };
  }

  private review(id: string, sequence: number): void {
    const known = this.reviewed[id];
    if (known !== undefined) this.reviewed[id] = Math.max(known, sequence);
  }

  private listed(route: Route): ConversationList {
    const params = new URL(route.request().url()).searchParams;
    const requested = Number(params.get("limit") ?? 500);
    const limit = Math.min(requested, this.conversationPageSize);
    const before = params.get("before");
    const all = this.list.conversations.map((entry) => this.derived(entry));
    const start = before
      ? Math.max(0, all.findIndex((entry) => entry.id === before) + 1)
      : 0;
    const slice = all.slice(start, start + limit);
    const hasMore = start + slice.length < all.length;
    const sequences = Object.values(this.messages)
      .flat()
      .map((item) => item.sequence);
    return {
      ...this.list,
      conversations: slice,
      truncated: this.list.truncated || hasMore,
      unread_total: all.reduce((total, entry) => total + entry.unread, 0),
      max_sequence: Math.max(0, ...sequences),
      next_before: hasMore ? (slice.at(-1)?.id ?? null) : null,
    };
  }

  private markAllRead(route: Route): Promise<void> {
    const body = (route.request().postDataJSON() ?? {}) as {
      network_id?: string | null;
      up_to_sequence?: number | null;
    };
    const ceiling = body.up_to_sequence ?? Number.MAX_SAFE_INTEGER;
    let updated = 0;
    let readSequence = 0;
    const conversations = this.list.conversations.map((entry) => {
      if (body.network_id && entry.network_id !== body.network_id) return entry;
      const derived = this.derived(entry);
      const target = Math.min(derived.latest_sequence, ceiling);
      this.review(entry.id, target);
      if (target <= entry.read_sequence)
        return { ...entry, replies_to_you: NO_REPLIES };
      updated += 1;
      readSequence = Math.max(readSequence, target);
      const unread = this.after(entry.id, target);
      return {
        ...entry,
        read_sequence: target,
        replies_to_you: NO_REPLIES,
        unread,
        ...(unread === 0 ? { peer_wrote_last: false } : {}),
      };
    });
    this.list = { ...this.list, conversations };
    return route.fulfill({ json: { updated, read_sequence: readSequence } });
  }

  /** A message as a page gives it, with its reactions and the message that it answers. */
  private attached(all: readonly Message[], item: Message): Message {
    const parent = all.find((other) => other.id === item.reply_to);
    const preview: ReplyPreview | null = parent
      ? {
          id: parent.id,
          sender: parent.sender,
          outgoing: parent.outgoing,
          at: parent.at,
          text: parent.text,
          text_state: parent.text_state,
        }
      : null;
    return {
      ...item,
      reply_preview: item.reply_preview ?? preview,
      reactions: all.filter(
        (other) => other.tapback && other.reply_to === item.id,
      ),
    };
  }

  /** A position never moves back, whatever a session that lags behind reports. */
  private async read(route: Route): Promise<void> {
    const id = this.id(route);
    const { sequence, reviewed_sequence = 0 } = route.request().postDataJSON();
    const known =
      this.list.conversations.find((item) => item.id === id)?.read_sequence ??
      0;
    const position = Math.max(known, sequence);
    const unread = this.after(id, position);
    this.change(id, {
      read_sequence: position,
      unread,
      ...(unread === 0 ? { peer_wrote_last: false } : {}),
    });
    this.review(id, reviewed_sequence);
    const entry = this.list.conversations.find((item) => item.id === id);
    await this.holdRead;
    await route.fulfill({
      json: {
        conversation_id: id,
        sequence: position,
        replies_to_you: entry ? this.replies(entry) : NO_REPLIES,
      },
    });
  }

  private id(route: Route): string {
    return new URL(route.request().url()).pathname.split("/").at(-2) ?? "";
  }

  private async page(route: Route): Promise<void> {
    const id = this.id(route);
    const found = this.list.conversations.find((item) => item.id === id);
    if (!found)
      return problem(
        route,
        404,
        "conversation_not_found",
        "This conversation does not exist.",
      );
    const query = new URL(route.request().url()).searchParams;
    if (query.get("reactions") !== "attached")
      throw new Error("A page of messages needs its reactions.");
    const stored = this.messages[id] ?? [];
    const all = stored.filter((item) => !item.tapback);
    const indexOf = (message: string | null): number =>
      all.findIndex((item) => item.id === message);
    const limit = Number(query.get("limit"));
    const [before, after, around] = ["before", "after", "around"].map((name) =>
      query.get(name),
    );
    const unread = found.unread
      ? all.findIndex(
          (item) => !item.outgoing && item.sequence > found.read_sequence,
        )
      : -1;
    if (around && indexOf(around) < 0)
      return problem(
        route,
        404,
        "message_not_found",
        "This message does not exist.",
      );
    const target = around
      ? indexOf(around)
      : query.get("anchor") === "unread"
        ? unread
        : -1;
    let from: number;
    let to = all.length;
    if (after) {
      from = indexOf(after) + 1;
      to = Math.min(to, from + limit);
    } else if (target >= 0) {
      const older = around ? (limit - 1) >> 1 : 5;
      from = Math.max(0, Math.min(target - older, to - limit));
      to = Math.min(to, from + limit);
    } else {
      if (before) to = Math.max(indexOf(before), 0);
      from = Math.max(0, to - limit);
    }
    const messages = all
      .slice(from, to)
      .reverse()
      .map((item) => this.attached(stored, item));
    const json: MessagePage = {
      conversation: this.derived(found),
      messages,
      next_before: from > 0 ? (messages.at(-1)?.id ?? null) : null,
      next_after: to < all.length ? (messages[0]?.id ?? null) : null,
      anchor_id: all[target]?.id ?? null,
      first_unread_id: all[unread]?.id ?? null,
    };
    // The answer has what was stored when the request arrived.
    const body = JSON.stringify(json);
    if (before) {
      this.earlierReads += 1;
      await this.holdEarlier;
    }
    await route.fulfill({ body, contentType: "application/json" });
  }

  private send(route: Route): Promise<void> {
    this.record(route, "send");
    if (this.nextSend) {
      const answer = this.nextSend;
      this.nextSend = null;
      return answer(route);
    }
    return this.accept(route);
  }

  accept(route: Route): Promise<void> {
    const id = this.id(route);
    const { text, reply_to, tapback } = route.request().postDataJSON();
    const items = this.messages[id] ?? [];
    this.messages[id] = items;
    const sequence = (items.at(-1)?.sequence ?? 0) + 1;
    const next = message(sequence, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text,
      tapback,
      reply_to,
      answers_packet: reply_to !== null,
      receptions: [],
      packet_id: null,
      delivery: delivery({
        command_id: `command-${sequence}`,
        changed_at: at(sequence),
        queued_at: at(sequence),
      }),
    });
    items.push(next);
    return route.fulfill({ status: 202, json: next });
  }

  /** Update one conversation in place for test setup. */
  update(id: string, changes: Partial<Conversation>): Conversation {
    return this.change(id, changes);
  }

  private open(route: Route): Promise<void> {
    this.record(route, "open");
    const direct = this.list.conversations.find((item) => item.id === DIRECT);
    return route.fulfill({ json: direct });
  }

  private change(id: string, changes: Partial<Conversation>): Conversation {
    const conversations = this.list.conversations.map((item) =>
      item.id === id ? { ...item, ...changes } : item,
    );
    this.list = { ...this.list, conversations };
    return conversations.find((item) => item.id === id) as Conversation;
  }

  private record(route: Route, call: string): void {
    const request = route.request();
    this.writes.push({
      call,
      body: request.postData() ? request.postDataJSON() : null,
      key: request.headers()["idempotency-key"],
    });
  }
}
