import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Snapshot, StreamMessage } from "../shared/types";
import { type EventHandlers, StreamHub, type StreamIO } from "./hub";
import { PORT_LEASE_MS, PORT_SWEEP_MS, WorkerPorts } from "./worker-ports";

const heartbeat = { type: "heartbeat" };
const subscribe = { type: "subscribe" };

function snapshot(sequence: number): Snapshot {
  return {
    cursor: `00000000-0000-4000-8000-000000000000:${sequence}`,
    occurred_at: "2026-12-23T00:00:00Z",
    fixture: true,
    nodes: [],
    sources: [],
    links: [],
  };
}

function fixture() {
  let sequence = 0;
  const connections: Array<{
    handlers: EventHandlers;
    close: ReturnType<typeof vi.fn>;
  }> = [];
  const read = vi.fn<StreamIO["snapshot"]>(async () => {
    sequence += 1;
    return snapshot(sequence);
  });
  const ports = new WorkerPorts(
    new StreamHub({
      snapshot: read,
      authenticate: async () => ({}),
      open(_cursor, handlers) {
        const connection = { handlers, close: vi.fn() };
        connections.push(connection);
        return connection;
      },
    }),
  );
  function tab() {
    const messages: StreamMessage[] = [];
    const port = {
      postMessage: vi.fn((message: StreamMessage) => {
        messages.push(message);
      }),
      close: vi.fn(),
    };
    const client = ports.connect(port);
    return {
      port,
      client,
      messages,
      cursors: () =>
        messages.flatMap((message) =>
          message.type === "snapshot" ? [message.snapshot.cursor] : [],
        ),
    };
  }
  return { ports, read, connections, tab };
}

/** Let the lease expire and the next sweep run. */
async function suspend(
  keepAlive?: ReturnType<ReturnType<typeof fixture>["tab"]>,
): Promise<void> {
  const until = Date.now() + PORT_LEASE_MS + PORT_SWEEP_MS;
  while (Date.now() < until) {
    await vi.advanceTimersByTimeAsync(15_000);
    keepAlive?.client.receive(heartbeat);
  }
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("shared worker port leases", () => {
  it("restores a swept tab with a new snapshot on its next heartbeat", async () => {
    const { ports, read, connections, tab } = fixture();
    const first = tab();
    first.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    expect(first.cursors()).toEqual([snapshot(1).cursor]);

    await suspend();
    expect(ports.subscribedCount).toBe(0);
    expect(connections[0]?.close).toHaveBeenCalledOnce();
    expect(first.port.close).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
    expect(read).toHaveBeenCalledOnce();

    first.client.receive(heartbeat);
    await vi.advanceTimersByTimeAsync(0);
    expect(ports.subscribedCount).toBe(1);
    expect(first.cursors()).toEqual([snapshot(1).cursor, snapshot(2).cursor]);
    expect(connections).toHaveLength(2);

    // The restored lease expires again without heartbeats.
    await suspend();
    expect(ports.subscribedCount).toBe(0);
  });

  it("restores a swept tab at once on a manual refresh while another tab stays live", async () => {
    const { ports, read, connections, tab } = fixture();
    const suspended = tab();
    const live = tab();
    suspended.client.receive(subscribe);
    live.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);

    await suspend(live);
    expect(ports.subscribedCount).toBe(1);
    expect(connections[0]?.close).not.toHaveBeenCalled();
    connections[0]?.handlers.change();
    await vi.advanceTimersByTimeAsync(0);
    expect(suspended.cursors()).toEqual([snapshot(1).cursor]);
    expect(live.cursors()).toEqual([snapshot(1).cursor, snapshot(2).cursor]);

    suspended.client.receive({ type: "refresh", mode: "explicit" });
    await vi.advanceTimersByTimeAsync(0);
    expect(ports.subscribedCount).toBe(2);
    expect(suspended.cursors()).toEqual([
      snapshot(1).cursor,
      snapshot(2).cursor,
      snapshot(3).cursor,
    ]);
    expect(read).toHaveBeenCalledTimes(3);
    expect(connections).toHaveLength(1);
  });

  it("keeps a tab subscribed while its heartbeats arrive", async () => {
    const { ports, connections, tab } = fixture();
    const first = tab();
    first.client.receive(subscribe);
    await suspend(first);
    await suspend(first);
    expect(ports.subscribedCount).toBe(1);
    expect(connections[0]?.close).not.toHaveBeenCalled();
  });

  it("refreshes at once by default and waits for the interval in the background", async () => {
    const { read, tab } = fixture();
    const first = tab();
    first.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);

    first.client.receive({ type: "refresh", mode: "background" });
    await vi.advanceTimersByTimeAsync(2_999);
    expect(read).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(read).toHaveBeenCalledTimes(2);

    first.client.receive({ type: "refresh" });
    expect(read).toHaveBeenCalledTimes(3);
  });
});

describe("shared worker sessions", () => {
  it("tells a tab that slept through a logout instead of joining the next session", async () => {
    const { ports, read, tab } = fixture();
    const suspended = tab();
    const live = tab();
    suspended.client.receive(subscribe);
    live.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    await suspend(live);

    live.client.receive({ type: "logout", reason: "logout" });
    live.client.receive({ type: "unsubscribe" });
    const next = tab();
    next.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    const reads = read.mock.calls.length;
    const seen = suspended.cursors();

    for (const wake of [heartbeat, { type: "refresh" }]) {
      suspended.client.receive(wake);
      await vi.advanceTimersByTimeAsync(0);
      expect(suspended.messages.at(-1)).toEqual({
        type: "signed-out",
        reason: "logout",
      });
    }
    expect(suspended.cursors()).toEqual(seen);
    expect(read).toHaveBeenCalledTimes(reads);
    expect(ports.subscribedCount).toBe(1);
  });

  it("does not let a late sign-out notice end the next session", async () => {
    const { ports, connections, tab } = fixture();
    const previous = tab();
    previous.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    connections[0]?.handlers.expired();
    expect(previous.messages.at(-1)).toEqual({
      type: "signed-out",
      reason: "expired",
    });
    expect(ports.subscribedCount).toBe(0);

    const next = tab();
    next.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    previous.client.receive({ type: "logout", reason: "expired" });
    expect(ports.subscribedCount).toBe(1);
    expect(next.messages.some((item) => item.type === "signed-out")).toBe(
      false,
    );
    expect(connections[1]?.close).not.toHaveBeenCalled();
  });

  it("notifies every subscribed tab once when the session ends", async () => {
    const { ports, tab } = fixture();
    const tabs = [tab(), tab()];
    for (const item of tabs) item.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    tabs[0]?.client.receive({ type: "logout", reason: "logout" });
    for (const item of tabs)
      expect(
        item.messages.filter((message) => message.type === "signed-out"),
      ).toEqual([{ type: "signed-out", reason: "logout" }]);
    expect(ports.subscribedCount).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("shared worker port teardown", () => {
  it("closes an unsubscribed port, stops all work, and ignores later messages", async () => {
    const { ports, read, connections, tab } = fixture();
    const first = tab();
    first.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    connections[0]?.handlers.change();

    first.client.receive({ type: "unsubscribe" });
    expect(first.port.close).toHaveBeenCalledOnce();
    expect(connections[0]?.close).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);

    first.client.receive(heartbeat);
    first.client.receive({ type: "refresh" });
    first.client.close();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(first.port.close).toHaveBeenCalledOnce();
    expect(ports.subscribedCount).toBe(0);
    expect(read).toHaveBeenCalledOnce();
  });

  it("closes a swept port that unsubscribes later", async () => {
    const { tab } = fixture();
    const first = tab();
    first.client.receive(subscribe);
    await suspend();
    first.client.receive({ type: "unsubscribe" });
    expect(first.port.close).toHaveBeenCalledOnce();
  });

  it("closes a port that rejects its first message", async () => {
    const { ports, tab } = fixture();
    const broken = tab();
    broken.port.postMessage.mockImplementation(() => {
      throw new Error("Synthetic port failure");
    });
    broken.client.receive(subscribe);
    await vi.advanceTimersByTimeAsync(0);
    expect(broken.port.close).toHaveBeenCalledOnce();
    expect(ports.subscribedCount).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("ignores malformed messages", () => {
    const { ports, tab } = fixture();
    const first = tab();
    for (const data of [null, "subscribe", 1, {}, { type: "unknown" }])
      first.client.receive(data);
    expect(ports.subscribedCount).toBe(0);
    expect(first.port.close).not.toHaveBeenCalled();
  });
});
