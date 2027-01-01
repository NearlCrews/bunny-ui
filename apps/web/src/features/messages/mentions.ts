import { getContext, setContext } from "svelte";
import type { Conversation, MessageNode } from "../../shared/messages-api";
import type { Snapshot } from "../../shared/types";
import { highlightSegments } from "./search";

/** The name of a radio by its ID, such as `!a1b2c3d4`, in one network. */
export type RadioNames = ReadonlyMap<string, string>;

export interface TextPart {
  readonly text: string;
  readonly hit: boolean;
  /** This part stands for the ID of a radio. */
  readonly mention?: boolean;
}

/** An app writes a mention as the ID of the radio. Nothing else may follow the ID. */
const MENTION = /@(![0-9a-f]{8})(?![0-9a-z_])/gi;
const NONE: RadioNames = new Map();

function add(
  names: Map<string, string>,
  id: string | null | undefined,
  name: string | null | undefined,
): void {
  const key = id?.toLowerCase();
  const known = name?.trim();
  // A radio without a name is called by its ID, which says nothing more.
  if (key && known && known.toLowerCase() !== key) names.set(key, known);
}

/** The names of one network, with these radios on top. */
export function withNodes(
  names: RadioNames | undefined,
  nodes: readonly MessageNode[],
): RadioNames {
  const result = new Map(names);
  for (const node of nodes) add(result, node.native_id, node.name);
  return result;
}

/** One map for each network, built once for a snapshot and not for each message. */
export function namesByNetwork(
  snapshot: Snapshot | null,
  conversations: readonly Conversation[],
): ReadonlyMap<string, RadioNames> {
  const networks = new Map<string, Map<string, string>>();
  const of = (id: string): Map<string, string> => {
    const names = networks.get(id) ?? new Map<string, string>();
    networks.set(id, names);
    return names;
  };
  for (const node of snapshot?.nodes ?? [])
    if (node.protocol === "meshtastic" && node.network_id)
      add(of(node.network_id), node.native_id, node.name);
  for (const { network_id, nodes, latest } of conversations)
    for (const node of latest ? [...nodes, latest.sender] : nodes)
      add(of(network_id), node.native_id, node.name);
  return networks;
}

/** Text in parts: mentions first, and then what a search found in the rest. */
export function textParts(
  text: string,
  names: RadioNames,
  terms: readonly string[] = [],
): TextPart[] {
  const parts: TextPart[] = [];
  let end = 0;
  for (const match of text.matchAll(MENTION)) {
    const name = names.get(match[1]?.toLowerCase() ?? "");
    if (!name) continue;
    parts.push(...highlightSegments(text.slice(end, match.index), terms));
    parts.push({
      text: `@${name}`,
      mention: true,
      // The search knows the ID, so a match in it marks the whole mention.
      hit: highlightSegments(match[0], terms).some((part) => part.hit),
    });
    end = match.index + match[0].length;
  }
  parts.push(...highlightSegments(text.slice(end), terms));
  return parts;
}

/** Text in one piece, for a place that shows no marks. */
export const namedText = (text: string, names: RadioNames): string =>
  textParts(text, names)
    .map((part) => part.text)
    .join("");

const NAMES = Symbol("message-names");
type Lookup = (networkId?: string) => RadioNames | undefined;

export const provideNames = (lookup: Lookup): Lookup =>
  setContext(NAMES, lookup);

/** The names that the page knows. Inside a conversation no network is necessary. */
export function useNames(): (networkId?: string) => RadioNames {
  const lookup = getContext<Lookup | undefined>(NAMES);
  return (networkId) => lookup?.(networkId) ?? NONE;
}
