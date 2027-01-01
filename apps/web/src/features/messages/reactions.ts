import type { Message } from "../../shared/messages-api";
import { byteLength } from "../../shared/text-limit";
import { textLabel } from "./labels";

export const MAX_REACTION_BYTES = 16;

export const QUICK_REACTIONS = [
  ["👍", "Thumbs up"],
  ["👎", "Thumbs down"],
  ["❤️", "Heart"],
  ["😂", "Laughter"],
  ["‼️", "Exclamation"],
  ["❓", "Question"],
] as const;

export interface ReactionGroup {
  key: string;
  label: string;
  items: Message[];
  mine: boolean;
  hasText: boolean;
  hasConflict: boolean;
}

/** Group non-canceled reactions by their visible text or missing-text label. */
export function groupReactions(reactions: readonly Message[]): ReactionGroup[] {
  const groups = new Map<string, ReactionGroup>();
  for (const item of reactions) {
    if (item.delivery?.state === "canceled") continue;
    const label = item.text ?? textLabel(item);
    const key = item.text !== null ? `text:${item.text}` : `missing:${label}`;
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        label,
        items: [],
        mine: false,
        hasText: item.text !== null,
        hasConflict: false,
      };
      groups.set(key, group);
    }
    group.items.push(item);
    if (item.outgoing) group.mine = true;
    if (item.conflicting) group.hasConflict = true;
  }
  return [...groups.values()];
}

export function hasOwnReaction(
  reactions: readonly Message[],
  emoji: string,
): boolean {
  return reactions.some(
    (item) =>
      item.outgoing &&
      item.delivery?.state !== "canceled" &&
      item.text === emoji,
  );
}

/** Tapbacks are single-line strings up to 16 UTF-8 bytes. */
export function cleanReactionInput(raw: string): string {
  return raw.replace(/\r?\n/g, "").trim();
}

export function validateReactionInput(raw: string): {
  text: string;
  bytes: number;
  tooLong: boolean;
  valid: boolean;
} {
  const text = cleanReactionInput(raw);
  const bytes = byteLength(text);
  const tooLong = bytes > MAX_REACTION_BYTES;
  return {
    text,
    bytes,
    tooLong,
    valid: bytes > 0 && !tooLong,
  };
}
