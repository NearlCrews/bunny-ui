import { isPermissionDenied, isUnauthorized, request } from "../../shared/api";
import { PendingRefresh } from "../../shared/pending-refresh";
import type {
  PendingWatch,
  WatchObservation,
} from "../../shared/watch-confirmations";
import type { WorkspaceFilters } from "./query";
import type { WorkspaceNode } from "./types";

/** Ordinary results usually confirm sooner, so most changes need no extra read. */
export const WATCH_READ_DELAY_MS = 1_500;

export type WatchReadRange = Pick<WorkspaceFilters, "since" | "until">;
type PendingWatches = Readonly<Record<string, PendingWatch>>;

interface NodePage {
  cursor: string;
  items: WorkspaceNode[];
}

/** Pending changes that the bounded snapshot cannot confirm, whatever its age. */
export function unseenWatches(
  pending: PendingWatches,
  snapshot: WatchObservation | null,
): PendingWatches {
  return Object.fromEntries(
    Object.entries(pending).filter(
      ([id]) => !snapshot?.nodes.some((node) => node.id === id),
    ),
  );
}

/**
 * Select one node in the workspace's time range. The other workspace filters
 * are left out, because the change itself can remove the node from them.
 */
export function watchReadPath(id: string, range: WatchReadRange): string {
  const query = new URLSearchParams({ node: id, limit: "1" });
  if (range.since && range.until) {
    query.set("since", range.since);
    query.set("until", range.until);
  }
  return `/workspace/nodes?${query}`;
}

function epochOf(cursor: string): string {
  return cursor.split(":", 1)[0] ?? "";
}

/**
 * Read each unseen node until its change settles. One round requests a node at
 * most once, and the next round waits for the delay after the previous one. The
 * observer decides whether a result confirms anything.
 */
export class WatchReader {
  private pending: PendingWatches = {};
  private range: WatchReadRange = { since: "", until: "" };
  /** Baselines from before a restore. No later cursor can confirm them. */
  private readonly unreachable = new Map<string, string>();
  private readonly scheduler = new PendingRefresh(
    ({ signal }) => this.read(signal),
    { debounceMs: WATCH_READ_DELAY_MS },
  );

  constructor(
    private readonly observe: (observation: WatchObservation) => void,
  ) {}

  /** Replace the changes to read. An empty selection cancels all work. */
  update(pending: PendingWatches, range: WatchReadRange): void {
    this.pending = pending;
    this.range = { since: range.since, until: range.until };
    if (this.reachable().length) this.scheduler.triggerBackground();
    else this.scheduler.cancel();
  }

  dispose(): void {
    this.pending = {};
    this.scheduler.dispose();
  }

  private reachable(): [string, PendingWatch][] {
    return Object.entries(this.pending).filter(
      ([id, { baselineCursor }]) => this.unreachable.get(id) !== baselineCursor,
    );
  }

  private async read(signal: AbortSignal): Promise<void> {
    for (const [id, { baselineCursor }] of this.reachable()) {
      try {
        const page = await request<NodePage>(watchReadPath(id, this.range), {
          signal,
        });
        if (signal.aborted) return;
        if (epochOf(page.cursor) !== epochOf(baselineCursor))
          this.unreachable.set(id, baselineCursor);
        this.observe({ cursor: page.cursor, nodes: page.items });
      } catch (error) {
        // Without access a retry cannot succeed. The next update starts again.
        if (isUnauthorized(error) || isPermissionDenied(error)) return;
      }
      // An observation can settle the last change, which cancels this round.
      if (signal.aborted) return;
    }
    if (this.reachable().length) this.scheduler.triggerBackground();
  }
}
