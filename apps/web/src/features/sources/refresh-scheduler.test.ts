import { afterEach, describe, expect, it, vi } from "vitest";
import { type RefreshMode, RefreshScheduler } from "./refresh-scheduler";

afterEach(() => {
  vi.useRealTimers();
});

describe("source refresh scheduler", () => {
  it("coalesces background updates without aborting an active request", async () => {
    vi.useFakeTimers();
    const calls: Array<{ mode: RefreshMode; aborted: boolean }> = [];
    const resolvers: Array<() => void> = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: (signal, mode) =>
        new Promise<void>((resolve) => {
          const entry = { mode, aborted: false };
          calls.push(entry);
          signal.addEventListener("abort", () => {
            entry.aborted = true;
          });
          resolvers.push(resolve);
        }),
    });

    scheduler.request("initial");
    scheduler.request("background");
    scheduler.request("background");
    scheduler.request("background");

    expect(calls).toHaveLength(1);
    expect(calls[0]).toEqual({ mode: "initial", aborted: false });

    resolvers[0]?.();
    await vi.advanceTimersByTimeAsync(0);
    expect(calls).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(499);
    expect(calls).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(calls).toHaveLength(2);
    expect(calls[1]).toEqual({ mode: "background", aborted: false });

    resolvers[1]?.();
    await vi.advanceTimersByTimeAsync(1000);
    expect(calls).toHaveLength(2);
    scheduler.dispose();
  });

  it("runs a queued manual refresh immediately after an in-flight request completes", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    const resolvers: Array<() => void> = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: (_signal, mode) =>
        new Promise<void>((resolve) => {
          modes.push(mode);
          resolvers.push(resolve);
        }),
    });

    scheduler.request("background");
    scheduler.request("background");
    scheduler.request("manual");
    expect(modes).toEqual(["background"]);

    resolvers[0]?.();
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["background", "manual"]);

    resolvers[1]?.();
    await vi.advanceTimersByTimeAsync(1000);
    expect(modes).toEqual(["background", "manual"]);
    scheduler.dispose();
  });

  it("cancels a pending background delay when a manual refresh arrives", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: async (_signal, mode) => {
        modes.push(mode);
      },
    });

    scheduler.request("initial");
    await vi.advanceTimersByTimeAsync(0);
    scheduler.request("background");
    await vi.advanceTimersByTimeAsync(100);
    expect(modes).toEqual(["initial"]);

    scheduler.request("manual");
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["initial", "manual"]);

    await vi.advanceTimersByTimeAsync(1000);
    expect(modes).toEqual(["initial", "manual"]);
    scheduler.dispose();
  });

  it("aborts active work on reset and suppresses future work after dispose", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: (signal) =>
        new Promise<void>((resolve) => {
          signals.push(signal);
          signal.addEventListener("abort", () => resolve());
        }),
    });

    scheduler.request("initial");
    expect(signals[0]?.aborted).toBe(false);

    scheduler.reset();
    expect(signals[0]?.aborted).toBe(true);

    scheduler.request("manual");
    expect(signals).toHaveLength(2);
    expect(signals[1]?.aborted).toBe(false);

    scheduler.dispose();
    expect(signals[1]?.aborted).toBe(true);

    scheduler.request("manual");
    await vi.advanceTimersByTimeAsync(1000);
    expect(signals).toHaveLength(2);
  });

  it("starts the first background call immediately and bounds later cooldowns", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: async (_signal, mode) => {
        modes.push(mode);
      },
    });

    scheduler.request("background");
    expect(modes).toEqual(["background"]);
    await vi.advanceTimersByTimeAsync(0);

    await vi.advanceTimersByTimeAsync(100);
    scheduler.request("background");
    await vi.advanceTimersByTimeAsync(200);
    scheduler.request("background");
    await vi.advanceTimersByTimeAsync(199);
    expect(modes).toEqual(["background"]);

    await vi.advanceTimersByTimeAsync(1);
    expect(modes).toEqual(["background", "background"]);
    await vi.advanceTimersByTimeAsync(0);

    scheduler.reset();
    scheduler.request("background");
    expect(modes).toEqual(["background", "background", "background"]);
    scheduler.dispose();
  });

  it("does not downgrade a queued manual refresh on later background ticks", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    const resolvers: Array<() => void> = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: (_signal, mode) =>
        new Promise<void>((resolve) => {
          modes.push(mode);
          resolvers.push(resolve);
        }),
    });

    scheduler.request("initial");
    scheduler.request("manual");
    scheduler.request("background");
    expect(modes).toEqual(["initial"]);

    resolvers[0]?.();
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["initial", "manual"]);

    resolvers[1]?.();
    await vi.advanceTimersByTimeAsync(1000);
    expect(modes).toEqual(["initial", "manual"]);
    scheduler.dispose();
  });

  it("cancels a pending background timer on reset", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: async (_signal, mode) => {
        modes.push(mode);
      },
    });

    scheduler.request("initial");
    await vi.advanceTimersByTimeAsync(0);
    scheduler.request("background");
    await vi.advanceTimersByTimeAsync(200);

    scheduler.reset();
    await vi.advanceTimersByTimeAsync(1000);
    expect(modes).toEqual(["initial"]);
    scheduler.dispose();
  });

  it("survives rejected and synchronously thrown runs without wedging", async () => {
    vi.useFakeTimers();
    const modes: RefreshMode[] = [];
    let attempt = 0;
    const scheduler = new RefreshScheduler({
      minBackgroundIntervalMs: 500,
      run: (_signal, mode) => {
        modes.push(mode);
        attempt += 1;
        if (attempt === 1) {
          throw new Error("Synthetic sync failure");
        }
        if (attempt === 2) {
          return Promise.reject(new Error("Synthetic async failure"));
        }
        return Promise.resolve();
      },
    });

    expect(() => scheduler.request("initial")).not.toThrow();
    scheduler.request("manual");
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["initial", "manual"]);

    scheduler.request("manual");
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["initial", "manual", "manual"]);
    scheduler.dispose();
  });
});
