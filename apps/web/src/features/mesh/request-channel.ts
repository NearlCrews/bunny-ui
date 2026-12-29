import type { NodeCommandCapabilities } from "../../shared/command-api";

type Sender = NodeCommandCapabilities["sources"][number];

export interface RequestChannel {
  radio: string;
  index: number;
  name: string;
}

const nameAt = (sender: Sender, index: number): string =>
  sender.channel_names?.[index] ?? "";

export function requestChannel(sender: Sender, index: number): RequestChannel {
  return {
    radio: JSON.stringify([sender.id, sender.physical_id]),
    index,
    name: nameAt(sender, index),
  };
}

const storageKey = (radio: string): string =>
  `bunnyui.remote-request-channel:${radio}`;
const selection = ({ index, name }: RequestChannel): string =>
  JSON.stringify([index, name]);

export function preferredRequestChannel(
  sender: Sender,
  draft: RequestChannel | null,
): RequestChannel | null {
  const indices = sender.channel_indices;
  if (!indices.length) return null;
  const first = requestChannel(sender, Math.min(...indices));
  if (
    draft?.radio === first.radio &&
    indices.includes(draft.index) &&
    nameAt(sender, draft.index) === draft.name
  )
    return draft;

  try {
    const stored = localStorage.getItem(storageKey(first.radio));
    if (stored === null) return first;
    for (const index of indices) {
      const option = { radio: first.radio, index, name: nameAt(sender, index) };
      if (stored === selection(option)) return option;
    }
  } catch {
    // A browser that blocks storage can still choose a channel for this request.
  }
  return first;
}

export function rememberRequestChannel(channel: RequestChannel): void {
  try {
    localStorage.setItem(storageKey(channel.radio), selection(channel));
  } catch {
    // Saving a preference must not affect the request that was accepted.
  }
}
