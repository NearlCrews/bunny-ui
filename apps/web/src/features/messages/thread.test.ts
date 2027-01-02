import { describe, expect, it } from "vitest";
import type {
  Conversation,
  ConversationList,
  Message,
  MessagePage,
  RepliesToYou,
} from "../../shared/messages-api";
import type { MessageSearchHit } from "../../shared/messages-search-api";
import { emptyDraft, type MessageDrafts } from "./draft";
import {
  applyMarkAllRead,
  clearDeletedCopies,
  covers,
  fromPages,
  isNew,
  lastSequence,
  preserveRead,
  reaches,
  sortConversations,
  withEarlier,
  withMessage,
  withNewer,
  withoutText,
  withRead,
} from "./thread";

const reception = (ingest_class: string): Message["receptions"][number] => ({
  ingest_class,
  source_id: "fictional-radio",
  source_name: null,
  received_at: "2026-12-25T12:00:00Z",
  via_mqtt: false,
  hops_away: null,
  snr_db: null,
  rssi_dbm: null,
});

const message = (
  sequence: number,
  changes: Partial<Message> = {},
): Message => ({
  id: `message-${sequence}`,
  sequence,
  at: new Date(Date.UTC(2026, 11, 25, 12, sequence)).toISOString(),
  sender: {
    id: "fictional-ridge",
    name: "Fictional Ridge",
    native_id: "!00000001",
    short_name: null,
    own: false,
  },
  outgoing: false,
  origin: "radio",
  text: `Text ${sequence}`,
  text_state: "stored",
  verified: false,
  conflicting: false,
  tapback: false,
  answers_packet: false,
  reply_to: null,
  delivery: null,
  decoding: null,
  receptions: [reception("live")],
  packet_id: null,
  reply_preview: null,
  to_you: false,
  reactions: [],
  ...changes,
});
const page = (
  messages: Message[],
  next_before: string | null = null,
  next_after: string | null = null,
): MessagePage => ({
  conversation: {} as Conversation,
  messages,
  next_before,
  next_after,
  anchor_id: null,
  first_unread_id: null,
});
const ids = (messages: readonly Message[]): string[] =>
  messages.map((item) => item.id);

describe("a conversation's messages", () => {
  it("shows pages in the order of time", () => {
    const first = fromPages([message(4), message(3)], "more");
    expect(first.before).toBe("more");
    const whole = withEarlier(first, page([message(2), message(1)]));
    expect(ids(whole.messages)).toEqual([
      "message-1",
      "message-2",
      "message-3",
      "message-4",
    ]);
    expect(whole.before).toBeNull();
  });

  it("knows when a new read covers everything on the screen", () => {
    const shown = fromPages([message(4), message(3)], "more");
    expect(reaches([message(5), message(4)], shown)).toBe(false);
    expect(reaches([message(5), message(4), message(3)], shown)).toBe(true);
    // The oldest message itself can be gone.
    expect(reaches([message(5), message(2)], shown)).toBe(true);
    expect(reaches([], shown)).toBe(true);
    expect(reaches([message(5)], null)).toBe(true);
  });

  it("adds nothing above the messages that a reader has on the screen", () => {
    const shown = fromPages([message(4), message(3)], "message-3");
    const read = [5, 4, 3, 2, 1].map((sequence) => message(sequence));
    const next = fromPages(read, null, shown);
    expect(ids(next.messages)).toEqual(["message-3", "message-4", "message-5"]);
    expect(next.before).toBe("message-3");
    // The oldest message on the screen is gone, so the next one is the oldest.
    const without = read.filter((item) => item.sequence !== 3);
    expect(fromPages(without, null, shown).before).toBe("message-4");
    // Everything on the screen is gone.
    const old = fromPages([message(1)], null, shown);
    expect(ids(old.messages)).toEqual(["message-1"]);
  });

  it("never moves a read position back and keeps later messages unread", () => {
    const messages = [
      message(3),
      message(4),
      message(5, { outgoing: true }),
      message(6, { origin: "decoding" }),
    ];
    const known = { read_sequence: 3, unread: 1 } as Conversation;
    expect(withRead(known, 2, messages)).toBe(known);
    expect(withRead(known, 3, messages)).toBe(known);
    expect(withRead(known, 4, messages)).toMatchObject({
      read_sequence: 4,
      unread: 0,
    });
    expect(
      withRead(known, 4, [
        ...messages,
        message(7),
        message(8, { text: null, text_state: "not_stored" }),
      ]).unread,
    ).toBe(1);
  });

  it("requires a live or delayed reception to mark a message as new", () => {
    const old = ["cached", "retained", "imported"].map(reception);
    expect(isNew(message(1, { receptions: [] }), 0)).toBe(false);
    expect(isNew(message(1, { receptions: old }), 0)).toBe(false);
    for (const kind of ["live", "delayed"])
      expect(
        isNew(message(1, { receptions: [...old, reception(kind)] }), 0),
      ).toBe(true);
    expect(
      isNew(
        message(1, {
          decoding: {
            job_id: "fictional-job",
            channel_id: "channel",
            key_revision: 1,
            at: "2026-12-25T12:00:00Z",
          },
        }),
        0,
      ),
    ).toBe(false);
    expect(isNew(message(1, { tapback: true }), 0)).toBe(false);
  });

  it("keeps an open historical window bounded on both ends during refresh", () => {
    const window = fromPages(
      [message(20), message(15), message(10)],
      "older-cursor",
      null,
      "newer-cursor",
    );
    const refreshed = fromPages(
      [message(30), message(20), message(15), message(10), message(5)],
      null,
      window,
      null,
    );
    expect(ids(refreshed.messages)).toEqual([
      "message-10",
      "message-15",
      "message-20",
    ]);
    expect(refreshed.before).toBe("message-10");
    expect(refreshed.after).toBe("newer-cursor");
  });

  it("preserves server unread counts above loaded messages until latest_sequence is read", () => {
    const conv = {
      read_sequence: 10,
      latest_sequence: 70,
      unread: 60,
      peer_wrote_last: true,
    } as Conversation;
    const partial = withRead(conv, 12, [message(11), message(12), message(13)]);
    expect(partial.unread).toBe(58);
    const done = withRead(conv, 70, [message(11), message(12)]);
    expect(done).toMatchObject({
      read_sequence: 70,
      unread: 0,
      peer_wrote_last: false,
    });
  });

  it("takes only replies to this person that are at least as new as the known ones", () => {
    const waiting = (count: number, reviewed: number): RepliesToYou => ({
      count,
      next_id: count ? `message-${reviewed + 1}` : null,
      next_sequence: count ? reviewed + 1 : null,
      reviewed_sequence: reviewed,
    });
    const at = (read: number, replies: RepliesToYou): Conversation =>
      ({
        read_sequence: read,
        unread: 0,
        replies_to_you: replies,
      }) as Conversation;
    const known = at(9, waiting(1, 6));
    // Reading goes on without a review, so each position decides alone.
    expect(preserveRead(at(4, waiting(0, 8)), known)).toMatchObject(
      at(9, waiting(0, 8)),
    );
    expect(preserveRead(at(12, waiting(3, 4)), known)).toMatchObject(
      at(12, waiting(1, 6)),
    );
    // Another reply can arrive without a review.
    expect(preserveRead(at(9, waiting(2, 6)), known).replies_to_you.count).toBe(
      2,
    );
  });

  it("keeps a confirmed read position when an older list arrives", () => {
    const known = {
      read_sequence: 4,
      unread: 0,
      stores_text: true,
      replies_to_you: { reviewed_sequence: 0 },
    } as Conversation;
    const stale = {
      read_sequence: 3,
      unread: 1,
      stores_text: false,
      replies_to_you: { reviewed_sequence: 0 },
    } as Conversation;
    expect(preserveRead(stale, known)).toMatchObject({
      read_sequence: 4,
      unread: 0,
      stores_text: false,
    });
    expect(preserveRead(known, stale)).toBe(known);
    expect(preserveRead(stale)).toBe(stale);
  });

  it("keeps the newer cursor until the newest page is loaded", () => {
    const window = fromPages([message(4), message(3)], "older", null, "newer");
    expect(window).toMatchObject({ before: "older", after: "newer" });
    const more = withNewer(window, page([message(6), message(5)], "x", "y"));
    expect(ids(more.messages)).toEqual([
      "message-3",
      "message-4",
      "message-5",
      "message-6",
    ]);
    expect(more).toMatchObject({ before: "older", after: "y" });
    expect(withNewer(more, page([message(7)])).after).toBeNull();
  });

  it("knows when a new read goes on to the newest message on the screen", () => {
    const window = fromPages([message(4), message(3)], "older", null, "newer");
    expect(covers([message(3), message(2)], window)).toBe(false);
    expect(covers([message(4), message(3)], window)).toBe(true);
    expect(covers([message(5)], window)).toBe(true);
    expect(covers([], window)).toBe(true);
  });

  it("puts a sent reaction on its message and removes the text of only one", () => {
    const reaction = (sequence: number, reply_to: string): Message =>
      message(sequence, { tapback: true, reply_to });
    let state = fromPages([message(2), message(1)], null);
    for (const item of [
      reaction(3, "message-1"),
      reaction(4, "message-1"),
      reaction(3, "message-1"),
      reaction(5, "message-0"),
    ])
      state = withMessage(state, item);
    expect(ids(state.messages)).toEqual(["message-1", "message-2"]);
    const reactions = () =>
      state.messages[0]?.reactions.map(({ id, text }) => [id, text]);
    expect(reactions()).toEqual([
      ["message-4", "Text 4"],
      ["message-3", "Text 3"],
    ]);
    state = withoutText(state, "message-4");
    expect(reactions()).toEqual([
      ["message-4", null],
      ["message-3", "Text 3"],
    ]);
    expect(state.messages[0]?.text).toBe("Text 1");
    expect(withoutText(state, "message-1").messages[0]).toMatchObject({
      text: null,
      text_state: "deleted",
    });
  });

  it("reads to the highest sequence, not to the latest time", () => {
    const state = withMessage(
      fromPages([message(9)], null),
      message(10, { at: "2026-12-25T11:00:00Z" }),
    );
    expect(ids(state.messages)).toEqual(["message-10", "message-9"]);
    expect(lastSequence(state.messages)).toBe(10);
    expect(lastSequence([])).toBe(0);
  });

  it("orders conversations by latest_at descending with empty ones last", () => {
    const conv = (id: string, latest_at: string | null): Conversation =>
      ({ id, latest_at }) as Conversation;
    const sorted = sortConversations([
      conv("a", null),
      conv("b", "2026-12-25T12:00:00Z"),
      conv("c", "2026-12-25T12:05:00Z"),
      conv("d", "2026-12-25T12:00:00Z"),
      conv("e", null),
    ]);
    expect(sorted.map((item) => item.id)).toEqual(["c", "d", "b", "e", "a"]);
  });

  it("clears all copies of a deleted or expired message across thread, drafts, conversation list, and search hits", () => {
    const parent = message(1, { text: "Secret ridge note" });
    const reply = message(2, {
      answers_packet: true,
      reply_to: "message-1",
      text: "Noted your message",
      reply_preview: {
        id: "message-1",
        sender: parent.sender,
        outgoing: false,
        at: parent.at,
        text: "Secret ridge note",
        text_state: "stored",
      },
    });
    const thread = fromPages([reply, parent], null);
    const drafts: MessageDrafts = {
      "conv-1": {
        ...emptyDraft(),
        text: "My reply",
        replyTo: {
          id: "message-1",
          name: "Fictional Ridge",
          snippet: "Secret ridge note",
          textState: "stored",
        },
      },
      "conv-2": {
        ...emptyDraft(),
        text: "Other draft",
        replyTo: {
          id: "message-9",
          name: "Other",
          snippet: "Keep this snippet",
          textState: "stored",
        },
      },
    };
    const conversations: Conversation[] = [
      {
        id: "conv-1",
        latest_sequence: 1,
        latest: {
          sender: parent.sender,
          outgoing: false,
          origin: "radio",
          text: "Secret ridge note",
          text_state: "stored",
        },
      } as Conversation,
      {
        id: "conv-2",
        latest_sequence: 9,
        latest: {
          sender: parent.sender,
          outgoing: false,
          origin: "radio",
          text: "Keep this preview",
          text_state: "stored",
        },
      } as Conversation,
    ];
    const hits: MessageSearchHit[] = [
      {
        conversation_id: "conv-1",
        conversation_kind: "channel",
        conversation_channel: "Trail",
        conversation_everyone: false,
        conversation_nodes: [],
        message: parent,
      },
      {
        conversation_id: "conv-1",
        conversation_kind: "channel",
        conversation_channel: "Trail",
        conversation_everyone: false,
        conversation_nodes: [],
        message: reply,
      },
    ];

    const single = clearDeletedCopies(
      { thread, drafts, conversations, hits },
      {
        kind: "message",
        id: "message-1",
        textState: "expired",
        conversationId: "conv-1",
        sequence: 1,
      },
    );

    expect(single.thread?.messages[0]).toMatchObject({
      text: null,
      text_state: "expired",
    });
    expect(single.thread?.messages[1]?.reply_preview).toMatchObject({
      id: "message-1",
      text: null,
      text_state: "expired",
    });
    // Draft keeps replyTo.id so replying stays possible, while snippet is cleared.
    expect(single.drafts?.["conv-1"]?.replyTo).toEqual({
      id: "message-1",
      name: "Fictional Ridge",
      snippet: "",
      textState: "expired",
    });
    expect(single.drafts?.["conv-2"]?.replyTo?.snippet).toBe(
      "Keep this snippet",
    );
    expect(single.conversations?.[0]?.latest).toMatchObject({
      text: null,
      text_state: "expired",
    });
    expect(single.conversations?.[1]?.latest?.text).toBe("Keep this preview");
    expect(single.hits).toHaveLength(1);
    expect(single.hits?.[0]?.message.id).toBe("message-2");
    expect(single.hits?.[0]?.message.reply_preview).toMatchObject({
      id: "message-1",
      text: null,
      text_state: "expired",
    });

    // Clearing one conversation clears its drafts, list preview, and hits, leaving others intact.
    const oneConv = clearDeletedCopies(
      { thread, drafts, conversations, hits },
      { kind: "conversation", conversationId: "conv-1" },
    );
    expect(oneConv.drafts?.["conv-1"]?.replyTo?.snippet).toBe("");
    expect(oneConv.drafts?.["conv-1"]?.replyTo?.id).toBe("message-1");
    expect(oneConv.drafts?.["conv-2"]?.replyTo?.snippet).toBe(
      "Keep this snippet",
    );
    expect(oneConv.conversations?.[0]?.latest?.text).toBeNull();
    expect(oneConv.conversations?.[1]?.latest?.text).toBe("Keep this preview");
    expect(oneConv.hits).toHaveLength(0);

    // Clearing all conversations clears drafts for closed conversations too.
    const all = clearDeletedCopies(
      { thread, drafts, conversations, hits },
      { kind: "all" },
    );
    expect(all.drafts?.["conv-1"]?.replyTo?.snippet).toBe("");
    expect(all.drafts?.["conv-2"]?.replyTo?.snippet).toBe("");
    expect(all.drafts?.["conv-2"]?.replyTo?.id).toBe("message-9");
    expect(all.conversations?.[0]?.latest?.text).toBeNull();
    expect(all.conversations?.[1]?.latest?.text).toBeNull();
    expect(all.hits).toHaveLength(0);
  });

  it("leaves only newer messages unread when marking all read", () => {
    const list = {
      // More than the sum: the count of each conversation has a limit.
      unread_total: 150,
      max_sequence: 50,
      conversations: [
        {
          id: "c1",
          latest_sequence: 40,
          read_sequence: 38,
          unread: 2,
          peer_wrote_last: true,
          replies_to_you: { count: 1, next_id: "a", reviewed_sequence: 30 },
        },
        {
          id: "c2",
          latest_sequence: 55,
          read_sequence: 47,
          unread: 3,
          peer_wrote_last: true,
          replies_to_you: { count: 0 },
        },
      ],
    } as unknown as ConversationList;

    const partial = applyMarkAllRead(list, 50);
    expect(partial.unread_total).toBe(3);
    expect(partial.conversations[0]).toMatchObject({
      unread: 0,
      peer_wrote_last: false,
      replies_to_you: { count: 0, next_id: null },
    });
    // The service stored the newest received message, which is before an own one at 40.
    const later = {
      ...partial.conversations[0],
      latest_sequence: 42,
      read_sequence: 39,
      unread: 1,
      peer_wrote_last: true,
      replies_to_you: { count: 1, next_id: "b", reviewed_sequence: 39 },
    } as Conversation;
    expect(preserveRead(later, partial.conversations[0])).toEqual(later);
    expect(partial.conversations[1]).toMatchObject({
      read_sequence: 47,
      unread: 3,
    });

    const complete = applyMarkAllRead(list, 55);
    expect(complete.unread_total).toBe(0);
  });
});
