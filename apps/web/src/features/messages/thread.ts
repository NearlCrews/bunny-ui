import type {
  Conversation,
  ConversationList,
  Message,
  MessagePage,
  MessageReaction,
  RepliesToYou,
} from "../../shared/messages-api";
import type { MessageSearchHit } from "../../shared/messages-search-api";
import type { MessageDrafts } from "./draft";

export type TextState = Message["text_state"];

export type DeletedCopyTarget =
  | {
      kind: "message";
      id: string;
      textState?: TextState;
      conversationId?: string;
      sequence?: number;
    }
  | { kind: "conversation"; conversationId: string }
  | { kind: "all" };

export interface CopyStores {
  thread?: ThreadState | null;
  drafts?: MessageDrafts;
  conversations?: readonly Conversation[];
  hits?: readonly MessageSearchHit[];
}

export interface ThreadState {
  /** From the oldest to the newest. */
  messages: Message[];
  /** Where the next earlier page starts, or null when nothing is earlier. */
  before: string | null;
  /** Where the next newer page starts when viewing history, or null at live end. */
  after: string | null;
}

const order = (first: Message, second: Message): number =>
  Date.parse(first.at) - Date.parse(second.at) ||
  (first.id === second.id ? 0 : first.id < second.id ? -1 : 1);

function merge(
  known: readonly Message[],
  added: readonly Message[],
): Message[] {
  const byId = new Map(known.map((message) => [message.id, message]));
  for (const message of added) byId.set(message.id, message);
  const merged = [...byId.values()].sort(order);
  const missing = new Map<string, TextState>();
  for (const item of merged) {
    if (item.text === null && item.text_state !== "stored") {
      missing.set(item.id, item.text_state);
    }
  }
  if (!missing.size) return merged;
  return merged.map((item) => {
    const parentState = item.reply_preview
      ? missing.get(item.reply_preview.id)
      : undefined;
    if (
      !item.reply_preview ||
      !parentState ||
      (item.reply_preview.text === null &&
        item.reply_preview.text_state === parentState)
    ) {
      return item;
    }
    return {
      ...item,
      reply_preview: {
        ...item.reply_preview,
        text: null,
        text_state: parentState,
      },
    };
  });
}

/** Whether pages that were read again, newest first, go back to the oldest message on the screen. */
export function reaches(
  read: readonly Message[],
  shown: ThreadState | null,
): boolean {
  const oldest = shown?.messages[0];
  const last = read.at(-1);
  return !oldest || !last || order(last, oldest) <= 0;
}

/** Whether pages that were read again, newest first, go on to the newest message on the screen. */
export function covers(read: readonly Message[], shown: ThreadState): boolean {
  const newest = shown.messages.at(-1);
  return !newest || !read[0] || order(read[0], newest) >= 0;
}

/**
 * Replace everything with pages that were just read, so no deleted text stays.
 * With `shown`, nothing older than the messages on the screen is added, because
 * that would move them away from the reader.
 */
export function fromPages(
  read: readonly Message[],
  before: string | null,
  shown: ThreadState | null = null,
  after: string | null = null,
): ThreadState {
  const messages = merge([], read);
  const oldest = shown?.messages[0];
  const newest = shown?.after ? shown.messages.at(-1) : undefined;
  let kept = oldest
    ? messages.filter((message) => order(message, oldest) >= 0)
    : messages;
  const trimmedOlder = kept.length < messages.length;
  const beforeNewerTrim = kept.length;
  if (newest) kept = kept.filter((message) => order(message, newest) <= 0);
  const trimmedNewer = kept.length < beforeNewerTrim;
  if (!kept[0]) return { messages, before, after };
  return {
    messages: kept,
    before: trimmedOlder ? kept[0].id : before,
    after: trimmedNewer ? (shown?.after ?? after) : after,
  };
}

export const withEarlier = (
  state: ThreadState,
  page: MessagePage,
): ThreadState => ({
  ...state,
  messages: merge(state.messages, page.messages),
  before: page.next_before,
});

export const withNewer = (
  state: ThreadState,
  page: MessagePage,
): ThreadState => ({
  ...state,
  messages: merge(state.messages, page.messages),
  after: page.next_after,
});

/** Add a message that was just sent. A reaction goes to the message that it answers. */
export const withMessage = (
  state: ThreadState,
  message: Message,
): ThreadState => ({
  ...state,
  messages: message.tapback
    ? state.messages.map((item) =>
        item.id === message.reply_to
          ? {
              ...item,
              reactions: [
                ...item.reactions.filter(({ id }) => id !== message.id),
                message,
              ],
            }
          : item,
      )
    : merge(state.messages, [message]),
});

/** Clear deleted or expired message text and every copy across thread, drafts, list, and search hits. */
export function clearDeletedCopies(
  stores: CopyStores,
  target: DeletedCopyTarget,
): CopyStores {
  const state: TextState =
    target.kind === "message" ? (target.textState ?? "deleted") : "deleted";
  const all = target.kind !== "message";
  const clearReaction = <T extends MessageReaction>(item: T): T => {
    const hit = all || item.id === target.id;
    return hit && (item.text !== null || item.text_state !== state)
      ? { ...item, text: null, text_state: state }
      : item;
  };
  const clearPreview = (
    preview: Message["reply_preview"],
  ): Message["reply_preview"] => {
    if (!preview) return null;
    const hit = all || preview.id === target.id;
    return hit && (preview.text !== null || preview.text_state !== state)
      ? { ...preview, text: null, text_state: state }
      : preview;
  };

  const result: CopyStores = {};

  if (stores.thread) {
    let changed = false;
    const messages = stores.thread.messages.map((item) => {
      const nextBase = clearReaction(item);
      const nextPreview = clearPreview(nextBase.reply_preview);
      let rxChanged = false;
      const nextReactions = nextBase.reactions.map((rx) => {
        const nextRx = clearReaction(rx);
        if (nextRx !== rx) rxChanged = true;
        return nextRx;
      });
      if (
        nextBase === item &&
        nextPreview === item.reply_preview &&
        !rxChanged
      ) {
        return item;
      }
      changed = true;
      return {
        ...nextBase,
        reply_preview: nextPreview,
        reactions: rxChanged ? nextReactions : nextBase.reactions,
      };
    });
    result.thread = changed ? { ...stores.thread, messages } : stores.thread;
  }

  if (stores.drafts) {
    let changed = false;
    const nextDrafts: MessageDrafts = { ...stores.drafts };
    for (const [convId, draft] of Object.entries(stores.drafts)) {
      if (!draft.replyTo) continue;
      const match =
        target.kind === "all" ||
        (target.kind === "conversation"
          ? convId === target.conversationId
          : draft.replyTo.id === target.id);
      if (
        match &&
        (draft.replyTo.snippet !== "" || draft.replyTo.textState !== state)
      ) {
        nextDrafts[convId] = {
          ...draft,
          replyTo: { ...draft.replyTo, snippet: "", textState: state },
        };
        changed = true;
      }
    }
    result.drafts = changed ? nextDrafts : stores.drafts;
  }

  if (stores.conversations) {
    let changed = false;
    const conversations = stores.conversations.map((conv) => {
      if (
        !conv.latest ||
        (conv.latest.text === null && conv.latest.text_state === state)
      ) {
        return conv;
      }
      const match =
        target.kind === "all" ||
        (target.kind === "conversation"
          ? conv.id === target.conversationId
          : (!target.conversationId || conv.id === target.conversationId) &&
            target.sequence !== undefined &&
            conv.latest_sequence === target.sequence);
      if (!match) return conv;
      changed = true;
      return {
        ...conv,
        latest: { ...conv.latest, text: null, text_state: state },
      };
    });
    result.conversations = changed ? conversations : stores.conversations;
  }

  if (stores.hits) {
    if (target.kind === "all") {
      result.hits = stores.hits.length ? [] : stores.hits;
    } else if (target.kind === "conversation") {
      const next = stores.hits.filter(
        (hit) => hit.conversation_id !== target.conversationId,
      );
      result.hits = next.length === stores.hits.length ? stores.hits : next;
    } else {
      let changed = false;
      const next: MessageSearchHit[] = [];
      for (const hit of stores.hits) {
        if (hit.message.id === target.id) {
          changed = true;
          continue;
        }
        const nextPreview = clearPreview(hit.message.reply_preview);
        if (nextPreview !== hit.message.reply_preview) {
          changed = true;
          next.push({
            ...hit,
            message: { ...hit.message, reply_preview: nextPreview },
          });
        } else {
          next.push(hit);
        }
      }
      result.hits = changed ? next : stores.hits;
    }
  }

  return result;
}

/** Remove the text of one message or reaction and any loaded reply preview answering it. */
export function withoutText(
  state: ThreadState,
  id: string,
  textState: TextState = "deleted",
): ThreadState {
  return (
    clearDeletedCopies({ thread: state }, { kind: "message", id, textState })
      .thread ?? state
  );
}

/** The service stops counting the unread messages of a conversation here. */
export const MAX_UNREAD = 100;

/**
 * Mark conversations up to `ceiling` as read. Only a newer message can be left:
 * the count of a conversation has a limit, so it cannot be taken from the total.
 * The positions stay those of the service, which can be lower than `ceiling`. A higher one
 * here would hide what arrives later.
 */
export function applyMarkAllRead(
  list: ConversationList,
  ceiling: number,
): ConversationList {
  let left = 0;
  const conversations = list.conversations.map((item) => {
    if (item.latest_sequence > ceiling) {
      left += item.unread;
      return item;
    }
    return {
      ...item,
      unread: 0,
      peer_wrote_last: false,
      replies_to_you: {
        ...item.replies_to_you,
        count: 0,
        next_id: null,
        next_sequence: null,
      },
    };
  });
  return { ...list, unread_total: left, conversations };
}

export const lastSequence = (messages: readonly Message[]): number =>
  messages.reduce((last, message) => Math.max(last, message.sequence), 0);

export const indexById = (
  messages: readonly Message[],
): ReadonlyMap<string, Message> =>
  new Map(messages.map((message) => [message.id, message]));

export const dateFromMs = (ms: number): Date => new Date(ms);

/** Whether a message counts as unread after a position. Reactions and textless rows never do. */
export const isNew = (message: Message, after: number): boolean =>
  !message.outgoing &&
  !message.tapback &&
  message.origin !== "decoding" &&
  !message.decoding &&
  message.receptions.some(
    ({ ingest_class }) => ingest_class === "live" || ingest_class === "delayed",
  ) &&
  message.text_state === "stored" &&
  message.sequence > after;

/** Order conversations with newest activity first, matching the server. */
export function sortConversations(
  items: readonly Conversation[],
): Conversation[] {
  return [...items].sort((a, b) => {
    if (a.latest_at && b.latest_at) {
      const diff = Date.parse(b.latest_at) - Date.parse(a.latest_at);
      if (diff !== 0) return diff;
    } else if (a.latest_at || b.latest_at) {
      return a.latest_at ? -1 : 1;
    }
    return a.id === b.id ? 0 : b.id < a.id ? -1 : 1;
  });
}

/** A late list or page may predate a read that the service already confirmed. */
export function preserveRead(
  next: Conversation,
  known?: Conversation,
): Conversation {
  if (!known) return next;
  const result =
    known.read_sequence > next.read_sequence
      ? {
          ...next,
          read_sequence: known.read_sequence,
          unread: known.unread,
          peer_wrote_last: known.peer_wrote_last,
        }
      : next;
  return withReplies(result, known.replies_to_you);
}

/** Keep what is known about the replies to this person when the answer reviewed less. */
export const withReplies = (
  next: Conversation,
  known: RepliesToYou,
): Conversation =>
  known.reviewed_sequence > next.replies_to_you.reviewed_sequence
    ? { ...next, replies_to_you: known }
    : next;

/** Take a read position. It never moves back, and server unread counts stay authoritative. */
export function withRead(
  conversation: Conversation,
  sequence: number,
  messages: readonly Message[],
): Conversation {
  if (sequence <= conversation.read_sequence) return conversation;
  const cleared = messages.filter(
    (message) =>
      isNew(message, conversation.read_sequence) &&
      message.sequence <= sequence,
  ).length;
  const loadedUnread = messages.filter((message) =>
    isNew(message, sequence),
  ).length;
  const unread =
    conversation.latest_sequence > 0 && sequence >= conversation.latest_sequence
      ? 0
      : Math.max(loadedUnread, conversation.unread - cleared);
  return {
    ...conversation,
    read_sequence: sequence,
    unread,
    ...(unread === 0 ? { peer_wrote_last: false } : {}),
  };
}
