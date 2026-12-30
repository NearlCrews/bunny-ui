import type {
  Movement,
  MovementPage,
} from "../../../../../../contracts/foundation-client/types.gen";
import { flightOf } from "./movements";
import type { Arrival } from "./packet-view.svelte";

/** The page shows this many, and a late report can still find its packet. */
const KEPT = 50;
/** An older packet goes only to the list. */
const FRESH_MS = 30_000;
export const MOVEMENT_WINDOW_MS = 15 * 60_000;

/** Keep labels for the packets still available in the list. */
export function movementNames(
  movements: readonly Movement[],
  known: ReadonlyMap<string, string>,
  updates: MovementPage["nodes"],
): Map<string, string> {
  const names = new Map(known);
  for (const { id, name } of updates) names.set(id, name);
  const kept = new Map<string, string>();
  for (const movement of movements) {
    const ids = [
      movement.sender,
      movement.destination,
      ...(movement.hearings ?? []).map(({ receiver }) => receiver),
      ...(movement.routes ?? []).flatMap(({ nodes }) => nodes),
    ];
    for (const id of ids) {
      const name = id && names.get(id);
      if (id && name) kept.set(id, name);
    }
  }
  return kept;
}

export function ruleArrivals(
  arrivals: readonly Arrival[],
  movements: readonly Movement[],
): Arrival[] {
  const commands = new Set(
    movements.flatMap(({ by_rule, command_id, kind }) =>
      by_rule && command_id && (kind === "route_request" || kind === "request")
        ? [command_id]
        : [],
    ),
  );
  return arrivals.filter(
    ({ movement: { kind, by_rule, command_id } }) =>
      command_id &&
      commands.has(command_id) &&
      (kind === "answer" ||
        kind === "route" ||
        (by_rule && (kind === "route_request" || kind === "request"))),
  );
}

/** Put a new page into the list. A repeated ID replaces what was known. */
export function mergeMovements(
  known: readonly Movement[],
  page: MovementPage,
): { movements: Movement[]; arrivals: Arrival[] } {
  const byId = new Map(known.map((item) => [item.id, item]));
  const now = Date.parse(page.cursor);
  const arrivals: Arrival[] = [];
  for (const movement of [...page.movements].reverse()) {
    const earlier = byId.get(movement.id);
    byId.set(movement.id, movement);
    if (now - Date.parse(movement.at) > FRESH_MS) continue;
    if (!earlier || flightOf(movement, earlier).steps.length)
      arrivals.push({ movement, earlier });
  }
  return {
    movements: [...byId.values()]
      .filter(({ at }) => Date.parse(at) >= now - MOVEMENT_WINDOW_MS)
      // Packets of the same moment keep the order of the server.
      .sort(
        (a, b) => Date.parse(b.at) - Date.parse(a.at) || (a.id < b.id ? 1 : -1),
      )
      .slice(0, KEPT),
    arrivals,
  };
}
