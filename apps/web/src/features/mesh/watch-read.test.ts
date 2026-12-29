import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type PendingWatch,
  WatchConfirmations,
} from "../../shared/watch-confirmations";
import {
  unseenWatches,
  WATCH_READ_DELAY_MS,
  WatchReader,
  watchReadPath,
} from "./watch-read";

const NODE = "fixture-node";
const DEFAULT_RANGE = { since: "", until: "" };

interface Reply {
  status?: number;
  cursor?: string;
  watched?: boolean;
}

function respond({
  status = 200,
  cursor = "epoch:1",
  watched = false,
}: Reply): Response {
  return {
    ok: status === 200,
    status,
    json: () =>
      Promise.resolve(
        status === 200
          ? { cursor, items: [{ id: NODE, watched }] }
          : {
              code: status === 403 ? "permission_denied" : "synthetic_failure",
              detail: "Synthetic failure.",
            },
      ),
  } as Response;
}

/** Connect the reader to real confirmations. The last reply repeats. */
function harness(...replies: Reply[]) {
  const fetched = vi.fn((_url: string, _options: RequestInit) => {
    const reply = replies.length > 1 ? replies.shift() : replies[0];
    return Promise.resolve(respond(reply ?? {}));
  });
  vi.stubGlobal("fetch", fetched);
  const settled = vi.fn();
  let pending: Record<string, PendingWatch> = {};
  const reader = new WatchReader((observation) => {
    confirmations.observe(observation);
  });
  const confirmations = new WatchConfirmations({
    changed: (next) => {
      pending = next;
      reader.update(pending, DEFAULT_RANGE);
    },
    settled,
    refresh: vi.fn(),
  });
  return { confirmations, reader, fetched, settled, pending: () => pending };
}

const nextRound = () => vi.advanceTimersByTimeAsync(WATCH_READ_DELAY_MS);

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("watch read selection", () => {
  it("selects the node alone, and keeps only an explicit time range", () => {
    expect(watchReadPath("mesh:a b", DEFAULT_RANGE)).toBe(
      "/workspace/nodes?node=mesh%3Aa+b&limit=1",
    );
    const filters = {
      watched: "false",
      source: "fixture-source",
      since: "2026-12-22T00:00:00.000Z",
      until: "2026-12-23T00:00:00.000Z",
    };
    const query = new URLSearchParams(
      watchReadPath(NODE, filters).split("?")[1],
    );
    expect(Object.fromEntries(query)).toEqual({
      node: NODE,
      limit: "1",
      since: filters.since,
      until: filters.until,
    });
  });

  it("reads only the changes that the snapshot omits", () => {
    const change = { desired: true, baselineCursor: "epoch:1", deadline: 0 };
    const pending = { shown: change, omitted: change };
    const snapshot = { cursor: "epoch:1", nodes: [{ id: "shown" }] };
    expect(unseenWatches(pending, snapshot)).toEqual({ omitted: change });
    expect(unseenWatches(pending, null)).toEqual(pending);
    expect(unseenWatches({}, snapshot)).toEqual({});
  });
});

describe("watch reads", () => {
  it("retries past older and opposite results until a newer match confirms", async () => {
    const { confirmations, fetched, settled, pending } = harness(
      { cursor: "epoch:4", watched: true },
      { cursor: "epoch:5", watched: true },
      { cursor: "epoch:6", watched: false },
      { status: 503 },
      { cursor: "epoch:7", watched: true },
    );
    confirmations.add(NODE, true, "epoch:5");
    expect(fetched).not.toHaveBeenCalled();
    for (let round = 1; round <= 4; round += 1) {
      await nextRound();
      expect(fetched).toHaveBeenCalledTimes(round);
      expect(settled).not.toHaveBeenCalled();
      expect(pending()[NODE]).toBeDefined();
    }
    await nextRound();
    expect(settled).toHaveBeenCalledExactlyOnceWith(NODE, "confirmed");
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetched).toHaveBeenCalledTimes(5);
    expect(vi.getTimerCount()).toBe(0);
    confirmations.dispose();
  });

  it("stops at the confirmation deadline when no result matches", async () => {
    const { confirmations, fetched, settled } = harness({
      cursor: "epoch:9",
      watched: false,
    });
    confirmations.add(NODE, true, "epoch:5");
    await vi.advanceTimersByTimeAsync(12_000);
    expect(settled).toHaveBeenCalledExactlyOnceWith(NODE, "unconfirmed");
    const requests = fetched.mock.calls.length;
    expect(requests).toBeGreaterThan(1);
    expect(requests).toBeLessThanOrEqual(12_000 / WATCH_READ_DELAY_MS);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetched).toHaveBeenCalledTimes(requests);
  });

  it("requests each node once in a round, however often updates arrive", async () => {
    const { confirmations, reader, fetched, pending } = harness({});
    confirmations.add(NODE, true, "epoch:5");
    confirmations.add("other-node", true, "epoch:5");
    for (let update = 0; update < 10; update += 1)
      reader.update(pending(), DEFAULT_RANGE);
    await nextRound();
    expect(fetched.mock.calls.map(([url]) => url)).toEqual([
      `/api/v1/workspace/nodes?node=${NODE}&limit=1`,
      "/api/v1/workspace/nodes?node=other-node&limit=1",
    ]);
    reader.dispose();
    confirmations.dispose();
  });

  it("aborts an active read when the changes are withdrawn, and can resume", async () => {
    const { confirmations, reader, fetched, settled, pending } = harness({
      cursor: "epoch:6",
      watched: true,
    });
    let release: (response: Response) => void = () => undefined;
    fetched.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    confirmations.add(NODE, true, "epoch:5");
    await nextRound();
    reader.update({}, DEFAULT_RANGE);
    expect(fetched.mock.calls[0]?.[1].signal?.aborted).toBe(true);
    release(respond({ cursor: "epoch:6", watched: true }));
    await nextRound();
    expect(fetched).toHaveBeenCalledOnce();
    expect(settled).not.toHaveBeenCalled();

    reader.update(pending(), DEFAULT_RANGE);
    await nextRound();
    expect(settled).toHaveBeenCalledExactlyOnceWith(NODE, "confirmed");
    confirmations.dispose();
  });

  it("does not retry after a restore, because no later cursor can confirm", async () => {
    const { confirmations, reader, fetched, settled, pending } = harness({
      cursor: "restored:900",
      watched: true,
    });
    confirmations.add(NODE, true, "epoch:5");
    await nextRound();
    reader.update(pending(), DEFAULT_RANGE);
    await vi.advanceTimersByTimeAsync(6_000);
    expect(fetched).toHaveBeenCalledOnce();
    expect(settled).not.toHaveBeenCalled();

    // A change made after the restore has a baseline that can be confirmed.
    confirmations.add(NODE, true, "restored:899");
    await nextRound();
    expect(settled).toHaveBeenCalledExactlyOnceWith(NODE, "confirmed");
    confirmations.dispose();
  });

  it.each([401, 403])("waits for an update after %i", async (status) => {
    const { confirmations, reader, fetched, settled, pending } = harness(
      { status },
      { cursor: "epoch:6", watched: true },
    );
    confirmations.add(NODE, true, "epoch:5");
    await nextRound();
    await nextRound();
    await nextRound();
    expect(fetched).toHaveBeenCalledOnce();
    reader.update(pending(), DEFAULT_RANGE);
    await nextRound();
    expect(settled).toHaveBeenCalledExactlyOnceWith(NODE, "confirmed");
    confirmations.dispose();
  });
});
