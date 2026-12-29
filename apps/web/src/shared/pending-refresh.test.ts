import { afterEach, describe, expect, it, vi } from "vitest";
import {
  FRESHNESS_INTERVAL_MS,
  LIVE_BACKGROUND_DELAY,
  notifyRefreshRequested,
  onRefreshRequested,
  PendingRefresh,
  type RefreshContext,
  type RefreshPurpose,
} from "./pending-refresh";

async function settle(): Promise<void> {
  for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
}

afterEach(() => {
  vi.useRealTimers();
});

describe("coalesced pending refresh scheduler", () => {
  it("coalesces rapid background updates without aborting an in-flight request", async () => {
    vi.useFakeTimers();
    const runs: Array<{
      context: RefreshContext;
      resolve: () => void;
    }> = [];
    const scheduler = new PendingRefresh(
      (context) =>
        new Promise<void>((resolve) => {
          runs.push({ context, resolve });
        }),
      { debounceMs: 100 },
    );

    scheduler.triggerBackground();
    expect(runs).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(100);
    expect(runs).toHaveLength(1);
    expect(runs[0]?.context.reason).toBe("background");
    expect(runs[0]?.context.signal.aborted).toBe(false);

    scheduler.triggerBackground();
    scheduler.triggerBackground();
    scheduler.triggerBackground();
    expect(runs).toHaveLength(1);
    expect(runs[0]?.context.signal.aborted).toBe(false);
    expect(scheduler.pending).toBe(true);

    runs[0]?.resolve();
    await settle();
    expect(runs).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(100);
    expect(runs).toHaveLength(2);
    expect(runs[1]?.context.reason).toBe("background");
    expect(runs[1]?.context.signal.aborted).toBe(false);

    runs[1]?.resolve();
    await settle();
    expect(scheduler.active).toBe(false);
    expect(scheduler.pending).toBe(false);
    scheduler.dispose();
  });

  it("does not starve under continuous idle background events", async () => {
    vi.useFakeTimers();
    const execute = vi.fn<() => Promise<void>>().mockResolvedValue(undefined);
    const scheduler = new PendingRefresh(execute, { debounceMs: 100 });

    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(60);
    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(40);
    expect(execute).toHaveBeenCalledTimes(1);
    await settle();
    scheduler.dispose();
  });

  it("aborts a stale in-flight request immediately on explicit refresh", async () => {
    vi.useFakeTimers();
    const runs: Array<{
      context: RefreshContext;
      resolve: () => void;
    }> = [];
    const scheduler = new PendingRefresh(
      (context) =>
        new Promise<void>((resolve) => {
          runs.push({ context, resolve });
        }),
      { debounceMs: 100 },
    );

    scheduler.triggerExplicit();
    expect(runs).toHaveLength(1);
    scheduler.triggerBackground();
    expect(scheduler.pending).toBe(true);

    scheduler.triggerExplicit();
    expect(runs).toHaveLength(2);
    expect(runs[0]?.context.signal.aborted).toBe(true);
    expect(runs[1]?.context.reason).toBe("explicit");
    expect(runs[1]?.context.signal.aborted).toBe(false);
    expect(scheduler.pending).toBe(false);

    runs[0]?.resolve();
    runs[1]?.resolve();
    await settle();
    await vi.advanceTimersByTimeAsync(200);
    expect(runs).toHaveLength(2);
    scheduler.dispose();
  });

  it("cancels queued work when paused and resumes cleanly on explicit trigger", async () => {
    vi.useFakeTimers();
    const runs: Array<{
      context: RefreshContext;
      resolve: () => void;
    }> = [];
    const scheduler = new PendingRefresh(
      (context) =>
        new Promise<void>((resolve) => {
          runs.push({ context, resolve });
        }),
      { debounceMs: 50 },
    );

    scheduler.triggerExplicit();
    scheduler.triggerBackground();
    scheduler.cancel();
    expect(runs[0]?.context.signal.aborted).toBe(true);
    expect(scheduler.active).toBe(false);
    expect(scheduler.pending).toBe(false);

    await vi.advanceTimersByTimeAsync(200);
    expect(runs).toHaveLength(1);

    scheduler.triggerExplicit();
    expect(runs).toHaveLength(2);
    runs[1]?.resolve();
    await settle();
    scheduler.dispose();
  });

  it("ignores triggers after disposal and survives rejected executions", async () => {
    vi.useFakeTimers();
    const execute = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new Error("Synthetic failure"))
      .mockResolvedValue(undefined);
    const scheduler = new PendingRefresh(execute, { debounceMs: 0 });

    scheduler.triggerExplicit();
    await settle();
    expect(scheduler.active).toBe(false);

    scheduler.triggerBackground();
    await settle();
    expect(execute).toHaveBeenCalledTimes(2);

    scheduler.dispose();
    scheduler.triggerExplicit();
    scheduler.triggerBackground();
    await settle();
    expect(execute).toHaveBeenCalledTimes(2);
  });

  it("cancels a pending idle background debounce on explicit refresh", async () => {
    vi.useFakeTimers();
    const reasons: RefreshContext["reason"][] = [];
    const scheduler = new PendingRefresh(
      async ({ reason }) => {
        reasons.push(reason);
      },
      { debounceMs: 100 },
    );

    scheduler.triggerBackground();
    expect(scheduler.pending).toBe(true);
    await vi.advanceTimersByTimeAsync(50);
    expect(reasons).toEqual([]);

    scheduler.triggerExplicit();
    expect(scheduler.pending).toBe(false);
    expect(reasons).toEqual(["explicit"]);

    await settle();
    await vi.advanceTimersByTimeAsync(200);
    expect(reasons).toEqual(["explicit"]);
    scheduler.dispose();
  });

  it("survives synchronous throws without wedging queued background work", async () => {
    vi.useFakeTimers();
    const reasons: RefreshContext["reason"][] = [];
    const scheduler = new PendingRefresh(
      ({ reason }) => {
        reasons.push(reason);
        if (reasons.length === 1) {
          throw new Error("Synthetic sync failure");
        }
      },
      { debounceMs: 100 },
    );

    expect(() => scheduler.triggerExplicit()).not.toThrow();
    scheduler.triggerBackground();
    await settle();
    expect(scheduler.active).toBe(false);
    expect(scheduler.pending).toBe(true);

    await vi.advanceTimersByTimeAsync(100);
    await settle();
    expect(reasons).toEqual(["explicit", "background"]);
    expect(scheduler.active).toBe(false);
    expect(scheduler.pending).toBe(false);
    scheduler.dispose();
  });

  it("ignores stale completions after an explicit refresh aborts an older run", async () => {
    vi.useFakeTimers();
    const runs: Array<{
      context: RefreshContext;
      resolve: () => void;
    }> = [];
    const scheduler = new PendingRefresh(
      (context) =>
        new Promise<void>((resolve) => {
          runs.push({ context, resolve });
        }),
      { debounceMs: 100 },
    );

    scheduler.triggerExplicit();
    scheduler.triggerExplicit();
    scheduler.triggerBackground();
    expect(runs).toHaveLength(2);
    expect(runs[0]?.context.signal.aborted).toBe(true);
    expect(runs[1]?.context.signal.aborted).toBe(false);

    runs[0]?.resolve();
    await settle();
    await vi.advanceTimersByTimeAsync(200);
    expect(scheduler.active).toBe(true);
    expect(scheduler.pending).toBe(true);
    expect(runs).toHaveLength(2);

    runs[1]?.resolve();
    await settle();
    await vi.advanceTimersByTimeAsync(100);
    expect(runs).toHaveLength(3);
    expect(runs[2]?.context.reason).toBe("background");

    runs[2]?.resolve();
    await settle();
    expect(scheduler.active).toBe(false);
    expect(scheduler.pending).toBe(false);
    scheduler.dispose();
  });
});

describe("adaptive live refresh policy", () => {
  /** Record each run's start and end while a request takes `durationMs()`. */
  function timedScheduler(durationMs: () => number) {
    const startedAt = Date.now();
    const runs: Array<{
      reason: RefreshContext["reason"];
      start: number;
      end: number | null;
      aborted: boolean;
    }> = [];
    const scheduler = new PendingRefresh(
      ({ signal, reason }) =>
        new Promise<void>((resolve) => {
          const run: (typeof runs)[number] = {
            reason,
            start: Date.now() - startedAt,
            end: null,
            aborted: false,
          };
          runs.push(run);
          signal.addEventListener("abort", () => {
            run.aborted = true;
          });
          setTimeout(() => {
            run.end = Date.now() - startedAt;
            resolve();
          }, durationMs());
        }),
      { backgroundDelay: LIVE_BACKGROUND_DELAY },
    );
    return { scheduler, runs };
  }

  it("bounds a minute of steady events without starving, overlapping, or losing the last one", async () => {
    vi.useFakeTimers();
    const { scheduler, runs } = timedScheduler(() => 200);

    for (let tick = 0; tick < 240; tick += 1) {
      scheduler.triggerBackground();
      await vi.advanceTimersByTimeAsync(250);
    }

    expect(runs.length).toBeGreaterThanOrEqual(15);
    expect(runs.length).toBeLessThanOrEqual(20);
    for (const [index, run] of runs.entries()) {
      const previous = runs[index - 1];
      if (previous) {
        const completed = previous.end ?? Number.POSITIVE_INFINITY;
        expect(run.start - completed).toBeGreaterThanOrEqual(3_000);
      }
      expect(run.aborted).toBe(false);
    }

    // The final event always gets a request that starts after it.
    const lastEvent = 239 * 250;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(runs.at(-1)?.start).toBeGreaterThanOrEqual(lastEvent);
    expect(scheduler.pending).toBe(false);
    scheduler.dispose();
  });

  it("waits longer after slow requests, up to a limit, and recovers after a fast one", async () => {
    vi.useFakeTimers();
    let duration = 5_000;
    const { scheduler, runs } = timedScheduler(() => duration);

    scheduler.triggerBackground();
    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(5_000 + 9_999);
    expect(runs).toHaveLength(1);
    duration = 60_000;
    await vi.advanceTimersByTimeAsync(1);
    expect(runs).toHaveLength(2);

    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(60_000 + 29_999);
    expect(runs).toHaveLength(2);
    duration = 100;
    await vi.advanceTimersByTimeAsync(1);
    expect(runs).toHaveLength(3);

    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(100 + 2_999);
    expect(runs).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);
    expect(runs).toHaveLength(4);
    scheduler.dispose();
  });

  it("runs explicit work at once during the wait and absorbs the pending update", async () => {
    vi.useFakeTimers();
    const { scheduler, runs } = timedScheduler(() => 100);

    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(100);
    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(500);
    expect(runs).toHaveLength(1);

    scheduler.triggerExplicit();
    expect(runs).toHaveLength(2);
    expect(runs[1]?.reason).toBe("explicit");
    expect(scheduler.pending).toBe(false);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(runs).toHaveLength(2);
    scheduler.dispose();
  });

  it("runs an immediate refresh after active work instead of aborting it", async () => {
    vi.useFakeTimers();
    const { scheduler, runs } = timedScheduler(() => 1_000);

    scheduler.triggerExplicit();
    scheduler.triggerImmediate();
    scheduler.triggerImmediate();
    scheduler.triggerBackground();
    expect(runs).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(1_000);
    expect(runs.map((run) => run.reason)).toEqual(["explicit", "background"]);
    expect(runs[0]?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(runs).toHaveLength(2);

    scheduler.triggerImmediate();
    expect(runs).toHaveLength(3);
    scheduler.dispose();
  });

  it("defers unchanged results to the freshness limit until a change brings them forward", async () => {
    vi.useFakeTimers();
    const { scheduler, runs } = timedScheduler(() => 100);

    scheduler.triggerExplicit();
    await vi.advanceTimersByTimeAsync(100);
    for (let tick = 0; tick < 29; tick += 1) {
      await vi.advanceTimersByTimeAsync(1_000);
      scheduler.triggerBackground(FRESHNESS_INTERVAL_MS);
    }
    await vi.advanceTimersByTimeAsync(999);
    expect(runs).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(runs).toHaveLength(2);

    scheduler.triggerBackground(FRESHNESS_INTERVAL_MS);
    await vi.advanceTimersByTimeAsync(100 + 1_000);
    scheduler.triggerBackground();
    // Another unchanged result must not postpone the pending change.
    scheduler.triggerBackground(FRESHNESS_INTERVAL_MS);
    await vi.advanceTimersByTimeAsync(1_999);
    expect(runs).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(runs).toHaveLength(3);
    scheduler.dispose();
  });

  it("keeps the wait bounded when the system clock moves backward", async () => {
    vi.useFakeTimers();
    const { scheduler, runs } = timedScheduler(() => 0);

    scheduler.triggerExplicit();
    await vi.advanceTimersByTimeAsync(0);
    vi.setSystemTime(Date.now() - 3_600_000);
    scheduler.triggerBackground();
    await vi.advanceTimersByTimeAsync(3_000);
    expect(runs).toHaveLength(2);
    scheduler.dispose();
  });

  it("drops the pending wait on cancel and dispose", async () => {
    vi.useFakeTimers();
    for (const stop of ["cancel", "dispose"] as const) {
      const { scheduler, runs } = timedScheduler(() => 0);
      scheduler.triggerExplicit();
      await vi.advanceTimersByTimeAsync(0);
      scheduler.triggerBackground();
      expect(scheduler.pending).toBe(true);

      scheduler[stop]();
      expect(vi.getTimerCount()).toBe(0);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(runs).toHaveLength(1);
      scheduler.dispose();
    }
  });
});

describe("explicit refresh notification", () => {
  it("reaches current listeners only", () => {
    const listener = vi.fn();
    const stop = onRefreshRequested(listener);
    notifyRefreshRequested();
    expect(listener).toHaveBeenCalledOnce();
    stop();
    notifyRefreshRequested();
    expect(listener).toHaveBeenCalledOnce();
  });

  it("separates authentication recovery from an ordinary observation refresh", () => {
    const purposes: RefreshPurpose[] = [];
    const recover = vi.fn<() => void>();
    const stops = [
      onRefreshRequested((purpose) => {
        purposes.push(purpose);
      }),
      onRefreshRequested((purpose) => {
        if (purpose === "authentication") recover();
      }),
    ];

    notifyRefreshRequested();
    expect(purposes).toEqual(["observation"]);
    expect(recover).not.toHaveBeenCalled();

    notifyRefreshRequested("authentication");
    expect(purposes).toEqual(["observation", "authentication"]);
    expect(recover).toHaveBeenCalledOnce();
    for (const stop of stops) stop();
  });
});
