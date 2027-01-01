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
  const kept = oldest
    ? messages.filter((message) => order(message, oldest) >= 0)
    : messages;
  return kept[0] && kept.length < messages.length
    ? { messages: kept, before: kept[0].id, after }
    : { messages, before, after };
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

/** Whether a message counts as unread after a position. One without text never does. */
export const isNew = (message: Message, after: number): boolean =>
  !message.outgoing &&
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
    ? { ...next, read_sequence: known.read_sequence, unread: known.unread }
    : next;
}

/** Take a read position. It never moves back, and later messages stay unread. */
export function withRead(
  conversation: Conversation,
  sequence: number,
  messages: readonly Message[],
): Conversation {
  if (sequence <= conversation.read_sequence) return conversation;
  return {
    ...conversation,
    read_sequence: sequence,
    unread: messages.filter((message) => isNew(message, sequence)).length,
  };
}
