import type { Message } from "../../shared/messages-api";

/** The first message of each exchange, with every loaded message that leads back to it. */
export type Exchanges = ReadonlyMap<string, readonly Message[]>;

const cache = new WeakMap<readonly Message[], Exchanges>();

export function openingWords(text: string, count = 3): string {
  const words = text.trim().split(/\s+/);
  return words.length > count
    ? `${words.slice(0, count).join(" ")}…`
    : words.join(" ");
}

/** The earliest loaded message that this one leads back to. */
function firstOf(
  message: Message,
  byId: ReadonlyMap<string, Message>,
): string | null {
  const seen = new Set([message.id]);
  let first = message;
  while (first.reply_to) {
    const answered = byId.get(first.reply_to);
    if (!answered) break;
    // Two messages can only answer each other when a radio used a packet ID again.
    if (seen.has(answered.id)) return null;
    seen.add(answered.id);
    first = answered;
  }
  return first.id;
}

/** The exchanges in these messages, in the order of the conversation. */
export function findExchanges(messages: readonly Message[]): Exchanges {
  const known = cache.get(messages);
  if (known) return known;
  const byId = new Map(messages.map((message) => [message.id, message]));
  const found = new Map<string, Message[]>();
  for (const message of messages) {
    const first = firstOf(message, byId);
    if (!first) continue;
    const members = found.get(first);
    if (members) members.push(message);
    else found.set(first, [message]);
  }
  for (const [id, members] of found) if (members.length < 2) found.delete(id);
  cache.set(messages, found);
  return found;
}
