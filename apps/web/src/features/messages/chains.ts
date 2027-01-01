import type { Message } from "../../shared/messages-api";
import { nodeName, textLabel } from "./labels";

export interface ReplyChain {
  /** Ultimate root message ID (may be unloaded). */
  readonly rootId: string;
  /** Loaded message ID where the Follow chip renders (root if loaded, else earliest loaded child). */
  readonly anchorId: string;
  readonly rootLoaded: boolean;
  /** Sender: first 3 words… */
  readonly label: string;
  /** Loaded messages in chronological order belonging to this chain. */
  readonly messages: readonly Message[];
  /** Number of loaded replies in this chain (excludes loaded root). */
  readonly replyCount: number;
  readonly latestAt: number;
}

export interface ChainIndex {
  /** Busiest first, then most recent. */
  readonly chains: readonly ReplyChain[];
  readonly byRoot: ReadonlyMap<string, ReplyChain>;
  readonly byAnchor: ReadonlyMap<string, ReplyChain>;
}

const cache = new WeakMap<readonly Message[], ChainIndex>();

export function openingWords(text: string, count = 3): string {
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (!words.length) return "";
  if (words.length <= count) return words.join(" ");
  return `${words.slice(0, count).join(" ")}…`;
}

function resolveRootId(
  message: Message,
  byId: ReadonlyMap<string, Message>,
): string | null {
  if (!message.reply_to) return null;
  const seen = new Set<string>([message.id]);
  let current: Message = message;
  while (current.reply_to) {
    const parentId = current.reply_to;
    if (seen.has(parentId)) return current.id;
    const parent = byId.get(parentId);
    if (!parent) return parentId;
    seen.add(parentId);
    current = parent;
  }
  return current.id;
}

function buildChainLabel(
  rootId: string,
  rootMessage: Message | undefined,
  members: readonly Message[],
): string {
  if (rootMessage) {
    const snippet = openingWords(rootMessage.text ?? textLabel(rootMessage));
    return `${nodeName(rootMessage.sender)}: ${snippet}`;
  }
  const preview =
    members.find((item) => item.reply_preview?.id === rootId)?.reply_preview ??
    members.find((item) => item.reply_preview !== null)?.reply_preview ??
    null;
  if (preview) {
    const snippet = openingWords(preview.text ?? textLabel(preview));
    return `${nodeName(preview.sender)}: ${snippet}`;
  }
  const first = members[0];
  if (!first) return "Reply chain";
  return `${nodeName(first.sender)}: ${openingWords(first.text ?? textLabel(first))}`;
}

export function buildReplyChains(messages: readonly Message[]): ChainIndex {
  const byId = new Map<string, Message>(
    messages.map((message) => [message.id, message]),
  );
  const groups = new Map<string, Message[]>();

  for (const message of messages) {
    const rootId = resolveRootId(message, byId);
    if (!rootId) continue;
    let group = groups.get(rootId);
    if (!group) {
      group = [];
      const root = byId.get(rootId);
      if (root && root.id !== message.id) group.push(root);
      groups.set(rootId, group);
    }
    if (!group.some((item) => item.id === message.id)) group.push(message);
  }

  const orderIndex = new Map<string, number>(
    messages.map((message, index) => [message.id, index]),
  );
  const chains: ReplyChain[] = [];
  for (const [rootId, rawMembers] of groups) {
    const members = [...rawMembers].sort(
      (a, b) => (orderIndex.get(a.id) ?? 0) - (orderIndex.get(b.id) ?? 0),
    );
    const rootMessage = byId.get(rootId);
    const replyCount = rootMessage ? members.length - 1 : members.length;
    if (replyCount < 1) continue;
    const anchor = rootMessage ?? members[0];
    if (!anchor) continue;
    const latestAt = members.reduce(
      (latest, item) => Math.max(latest, Date.parse(item.at) || 0),
      0,
    );
    chains.push({
      rootId,
      anchorId: anchor.id,
      rootLoaded: Boolean(rootMessage),
      label: buildChainLabel(rootId, rootMessage, members),
      messages: members,
      replyCount,
      latestAt,
    });
  }

  chains.sort(
    (a, b) =>
      b.messages.length - a.messages.length ||
      b.latestAt - a.latestAt ||
      (a.rootId < b.rootId ? -1 : a.rootId > b.rootId ? 1 : 0),
  );

  return {
    chains,
    byRoot: new Map(chains.map((chain) => [chain.rootId, chain])),
    byAnchor: new Map(chains.map((chain) => [chain.anchorId, chain])),
  };
}

/** Cached chain index per messages array reference. */
export function indexChains(messages: readonly Message[]): ChainIndex {
  const existing = cache.get(messages);
  if (existing) return existing;
  const computed = buildReplyChains(messages);
  cache.set(messages, computed);
  return computed;
}

export function filterChainMessages(
  messages: readonly Message[],
  chainId: string,
): readonly Message[] {
  return indexChains(messages).byRoot.get(chainId)?.messages ?? messages;
}
