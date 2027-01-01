import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../shared/api";
import type { Snapshot, StreamMessage } from "../shared/types";
import {
  type EventHandlers,
  openEvents,
  StreamHub,
  type StreamIO,
} from "./hub";

function snapshot(sequence = 1): Snapshot {
  return {
    cursor: `00000000-0000-4000-8000-000000000000:${sequence}`,
    occurred_at: "2026-12-23T00:00:00Z",
    fixture: true,
    nodes: [],
    sources: [],
    links: [],
  };
}

async function settle(): Promise<void> {
  for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
}

function fixture() {
  const connections: {
    cursor: string;
    handlers: EventHandlers;
    close: ReturnType<typeof vi.fn>;
  }[] = [];
  const read = vi.fn<StreamIO["snapshot"]>().mockResolvedValue(snapshot());
  const authenticate = vi.fn<StreamIO["authenticate"]>().mockResolvedValue({});
  const io: StreamIO = {
    snapshot: read,
    authenticate,
    open(cursor, handlers) {
      const connection = { cursor, handlers, close: vi.fn() };
      connections.push(connection);
      return connection;
    },
  };
  const messages: StreamMessage[] = [];
  const hub = new StreamHub(io);
  return { hub, read, authenticate, connections, messages };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("shared snapshot and stream lifecycle", () => {
  it("multiplexes subscribers onto one stream after a consistent snapshot", async () => {
    const { hub, connections, messages } = fixture();
    const first = hub.subscribe((message) => messages.push(message));
    const second = hub.subscribe(() => {});
    await settle();
    expect(connections).toHaveLength(1);
    expect(connections[0]?.cursor).toBe(snapshot().cursor);
    expect(messages.some((message) => message.type === "snapshot")).toBe(true);
    first();
    expect(connections[0]?.close).not.toHaveBeenCalled();
    second();
    expect(connections[0]?.close).toHaveBeenCalledOnce();
  });

  it("replays the actual stream state to clients joining an existing connection", async () => {
    const { hub, connections, read } = fixture();
    const first = hub.subscribe(() => {});
    await settle();
    connections[0]?.handlers.opened();
    const joined: StreamMessage[] = [];
    const second = hub.subscribe((message) => joined.push(message));
    expect(joined).toEqual([
      { type: "snapshot", snapshot: snapshot() },
      {
        type: "state",
        state: "connected",
        detail: "Connected.",
      },
    ]);

    connections[0]?.handlers.error();
    const reconnecting: StreamMessage[] = [];
    const third = hub.subscribe((message) => reconnecting.push(message));
    expect(reconnecting.at(-1)).toMatchObject({
      type: "state",
      state: "reconnecting",
    });
    expect(read).toHaveBeenCalledOnce();
    expect(connections).toHaveLength(1);
    first();
    second();
    third();
    await settle();
  });

  it("resynchronizes from a fresh snapshot and ignores the old connection's callbacks", async () => {
    const { hub, read, connections, messages } = fixture();
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    const previous = connections[0];
    read.mockResolvedValueOnce(snapshot(9));
    previous?.handlers.resync();
    await settle();
    expect(previous?.close).toHaveBeenCalledOnce();
    expect(connections).toHaveLength(2);
    expect(connections[1]?.cursor).toBe(snapshot(9).cursor);
    previous?.handlers.expired();
    expect(messages.at(-1)?.type).not.toBe("signed-out");
    stop();
  });

  it("aborts pending reads and never publishes a late snapshot after logout", async () => {
    const { hub, read, connections, messages } = fixture();
    let finish: ((value: Snapshot) => void) | undefined;
    let signal: AbortSignal | undefined;
    read.mockImplementation((abortSignal) => {
      signal = abortSignal;
      return new Promise((resolve) => {
        finish = resolve;
      });
    });
    const stop = hub.subscribe((message) => messages.push(message));
    hub.signOut();
    expect(signal?.aborted).toBe(true);
    finish?.(snapshot(2));
    await settle();
    expect(connections).toHaveLength(0);
    expect(messages.at(-1)).toEqual({ type: "signed-out", reason: "expired" });
    expect(messages.some((message) => message.type === "snapshot")).toBe(false);
    stop();
  });

  it("turns an initial 401 into sign-out without opening an unauthenticated stream", async () => {
    const { hub, read, connections, messages } = fixture();
    read.mockRejectedValue(
      new ApiError(401, "auth_required", "Sign in again."),
    );
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    expect(connections).toHaveLength(0);
    expect(messages.at(-1)).toEqual({ type: "signed-out", reason: "expired" });
    stop();
  });

  it("closes and notifies every subscriber when an active session expires", async () => {
    const { hub, connections, messages } = fixture();
    const other = vi.fn();
    const stop = hub.subscribe((message) => messages.push(message));
    const stopOther = hub.subscribe(other);
    await settle();
    connections[0]?.handlers.expired();
    expect(connections[0]?.close).toHaveBeenCalledOnce();
    expect(messages.at(-1)).toEqual({ type: "signed-out", reason: "expired" });
    expect(other).toHaveBeenLastCalledWith({
      type: "signed-out",
      reason: "expired",
    });
    stop();
    stopOther();
  });

  it("cancels retry timers when the last client leaves", async () => {
    vi.useFakeTimers();
    const { hub, read } = fixture();
    read.mockRejectedValue(new Error("Synthetic outage"));
    const stop = hub.subscribe(() => {});
    await settle();
    expect(read).toHaveBeenCalledOnce();
    stop();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(read).toHaveBeenCalledOnce();
  });

  it("distinguishes explicit logout so clients can erase sensitive UI state", async () => {
    const { hub, connections, messages } = fixture();
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    hub.signOut("logout");
    expect(connections[0]?.close).toHaveBeenCalledOnce();
    expect(messages.at(-1)).toEqual({ type: "signed-out", reason: "logout" });
    stop();
  });

  it("refreshes snapshots while connected without flickering back to connecting", async () => {
    const { hub, read, connections, messages } = fixture();
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    connections[0]?.handlers.opened();
    const statesBefore = messages.filter((message) => message.type === "state");
    read.mockResolvedValueOnce({
      ...snapshot(1),
      occurred_at: "2026-12-23T00:01:00Z",
    });
    hub.refresh();
    await settle();
    const addedStates = messages
      .filter((message) => message.type === "state")
      .slice(statesBefore.length);
    expect(addedStates.some((message) => message.state === "connecting")).toBe(
      false,
    );
    expect(messages.at(-2)).toEqual({
      type: "snapshot",
      snapshot: { ...snapshot(1), occurred_at: "2026-12-23T00:01:00Z" },
    });
    stop();
  });

  it("signals session expiry when a periodic refresh receives HTTP 401", async () => {
    const { hub, read, connections, messages } = fixture();
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    connections[0]?.handlers.opened();
    read.mockRejectedValueOnce(
      new ApiError(401, "auth_required", "Sign in again."),
    );
    hub.refresh();
    await settle();
    expect(connections[0]?.close).toHaveBeenCalledOnce();
    expect(messages.at(-1)).toEqual({ type: "signed-out", reason: "expired" });
    stop();
  });
});

describe("bounded event refreshes", () => {
  it("limits a minute of steady events and still publishes the last one", async () => {
    vi.useFakeTimers();
    const { hub, read, connections, messages } = fixture();
    let sequence = 1;
    let active = 0;
    let overlap = 0;
    read.mockImplementation(async () => {
      active += 1;
      overlap = Math.max(overlap, active);
      const captured = sequence;
      await new Promise((resolve) => setTimeout(resolve, 200));
      active -= 1;
      return snapshot(captured);
    });
    const stop = hub.subscribe((message) => messages.push(message));
    await vi.advanceTimersByTimeAsync(200);
    connections[0]?.handlers.opened();

    for (let second = 0; second < 60; second += 1) {
      sequence += 1;
      connections[0]?.handlers.change();
      await vi.advanceTimersByTimeAsync(1_000);
    }
    expect(read.mock.calls.length).toBeGreaterThanOrEqual(15);
    expect(read.mock.calls.length).toBeLessThanOrEqual(21);
    expect(overlap).toBe(1);

    await vi.advanceTimersByTimeAsync(10_000);
    const last = messages.findLast((message) => message.type === "snapshot");
    expect(last).toEqual({ type: "snapshot", snapshot: snapshot(sequence) });
    expect(connections).toHaveLength(1);
    stop();
  });

  it("lengthens the interval after a slow snapshot", async () => {
    vi.useFakeTimers();
    const { hub, read, connections } = fixture();
    read.mockImplementation(
      () =>
        new Promise((resolve) => setTimeout(() => resolve(snapshot()), 4_000)),
    );
    const stop = hub.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(4_000);
    connections[0]?.handlers.opened();
    connections[0]?.handlers.change();
    await vi.advanceTimersByTimeAsync(7_999);
    expect(read).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(read).toHaveBeenCalledTimes(2);
    stop();
  });

  it("runs an explicit refresh at once and absorbs the pending event", async () => {
    vi.useFakeTimers();
    const { hub, read, connections } = fixture();
    const stop = hub.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    connections[0]?.handlers.opened();
    connections[0]?.handlers.change();
    hub.refreshInBackground();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(read).toHaveBeenCalledTimes(1);

    hub.refresh();
    expect(read).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(read).toHaveBeenCalledTimes(2);
    stop();
  });

  it("queues an explicit refresh behind the active request", async () => {
    vi.useFakeTimers();
    const { hub, read } = fixture();
    const signals: Array<AbortSignal | undefined> = [];
    read.mockImplementation((signal) => {
      signals.push(signal);
      return new Promise((resolve) =>
        setTimeout(() => resolve(snapshot()), 500),
      );
    });
    const stop = hub.subscribe(() => {});
    hub.refresh();
    hub.refresh();
    expect(signals).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(500);
    expect(signals).toHaveLength(2);
    expect(signals[0]?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(signals).toHaveLength(2);
    stop();
  });

  it("shares the initial request with a subscriber that joins during it", async () => {
    const { hub, read, connections } = fixture();
    const joined: StreamMessage[] = [];
    const stop = hub.subscribe(() => {});
    const stopJoined = hub.subscribe((message) => joined.push(message));
    await settle();
    expect(read).toHaveBeenCalledOnce();
    expect(connections).toHaveLength(1);
    expect(joined).toContainEqual({ type: "snapshot", snapshot: snapshot() });
    stop();
    stopJoined();
  });

  it("drops a pending event refresh when the last client leaves or signs out", async () => {
    vi.useFakeTimers();
    for (const end of ["leave", "sign out"]) {
      const { hub, read, connections } = fixture();
      const stop = hub.subscribe(() => {});
      await vi.advanceTimersByTimeAsync(0);
      connections[0]?.handlers.opened();
      connections[0]?.handlers.change();
      expect(vi.getTimerCount()).toBe(1);

      if (end === "leave") stop();
      else hub.signOut("logout");
      expect(vi.getTimerCount()).toBe(0);
      connections[0]?.handlers.change();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(read).toHaveBeenCalledOnce();
      stop();
    }
  });

  it("emits messages-changed only for messages.changed SSE events", async () => {
    const { hub, connections, messages } = fixture();
    const stop = hub.subscribe((message) => messages.push(message));
    await settle();
    connections[0]?.handlers.opened();
    connections[0]?.handlers.change();
    expect(
      messages.filter((message) => message.type === "messages-changed"),
    ).toHaveLength(0);
    connections[0]?.handlers.messagesChanged();
    expect(
      messages.filter((message) => message.type === "messages-changed"),
    ).toHaveLength(1);
    stop();

    const listeners = new Map<string, EventListener[]>();
    const original = globalThis.EventSource;
    class FakeEventSource {
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onmessage: (() => void) | null = null;
      addEventListener(name: string, listener: EventListener): void {
        listeners.set(name, [...(listeners.get(name) ?? []), listener]);
      }
      close(): void {}
    }
    vi.stubGlobal("EventSource", FakeEventSource);
    try {
      const change = vi.fn();
      const messagesChanged = vi.fn();
      const conn = openEvents("cursor-1", {
        change,
        messagesChanged,
        resync: vi.fn(),
        expired: vi.fn(),
        opened: vi.fn(),
        error: vi.fn(),
      });
      for (const listener of listeners.get("source.observation") ?? [])
        listener(new Event("source.observation"));
      expect(change).toHaveBeenCalledTimes(1);
      expect(messagesChanged).toHaveBeenCalledTimes(0);
      for (const listener of listeners.get("messages.changed") ?? [])
        listener(new Event("messages.changed"));
      expect(change).toHaveBeenCalledTimes(2);
      expect(messagesChanged).toHaveBeenCalledTimes(1);
      conn.close();
    } finally {
      vi.stubGlobal("EventSource", original);
    }
  });
});
