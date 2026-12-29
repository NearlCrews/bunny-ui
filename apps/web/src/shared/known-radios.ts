import type { WorkspaceNode } from "../../../../contracts/foundation-client/types.gen";
import { request } from "./api";

interface Heard {
  native_id?: string | null | undefined;
  name: string;
}

/** One entry for each ID, by name. Two mesh groups can both hold the same radio. */
export function radiosById(
  nodes: readonly Heard[],
): [id: string, name: string][] {
  const names = new Map<string, string>();
  for (const { native_id: id, name } of nodes)
    if (id?.startsWith("!") && (names.get(id) ?? id) === id)
      names.set(id, name);
  return [...names].sort(([, one], [, two]) => one.localeCompare(two));
}

/** Every Meshtastic radio that BunnyUI heard: its ID, and its name. */
export async function knownRadios(
  signal?: AbortSignal,
): Promise<[id: string, name: string][]> {
  const { nodes } = await request<{ nodes: WorkspaceNode[] }>("/workspace", {
    signal,
  });
  return radiosById(nodes);
}
