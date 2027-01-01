import type {
  Conversation,
  Message,
  MessagePage,
  MessageReaction,
} from "../../shared/messages-api";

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
  return [...byId.values()].sort(order);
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

/** Remove the text of one message or reaction. */
export function withoutText(state: ThreadState, id: string): ThreadState {
  const clear = <T extends MessageReaction>(item: T): T =>
    item.id === id ? { ...item, text: null, text_state: "deleted" } : item;
  return {
    ...state,
    messages: state.messages.map((item) => ({
      ...clear(item),
      reactions: item.reactions.map(clear),
    })),
  };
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
  return known && known.read_sequence > next.read_sequence
    ? {
        ...next,
        read_sequence: known.read_sequence,
        unread: known.unread,
        peer_wrote_last: known.peer_wrote_last,
        unread_replies_to_own: known.unread_replies_to_own,
      }
    : next;
}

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
    ...(unread === 0
      ? { peer_wrote_last: false, unread_replies_to_own: 0 }
      : {}),
  };
}
