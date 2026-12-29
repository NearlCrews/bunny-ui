import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Snapshot } from "./types";
import { type PendingWatch, WatchConfirmations } from "./watch-confirmations";

function snapshot(cursor: string, watched: boolean): Snapshot {
  return {
    cursor,
    occurred_at: "2026-12-23T00:00:00Z",
    fixture: true,
    sources: [],
    links: [],
    nodes: [
      {
        id: "fixture-node",
        name: "Synthetic node",
        protocol: "meshtastic",
        network_id: "fixture-network",
        source_id: "fixture-source",
        watched,
      },
    ],
  };
}

function fixture() {
  let pending: Record<string, PendingWatch> = {};
  const refresh = vi.fn();
  const settled = vi.fn();
  const confirmations = new WatchConfirmations({
    changed: (next) => {
      pending = next;
    },
    refresh,
    settled,
  });
  return { confirmations, refresh, settled, pending: () => pending };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("watch confirmation bounds", () => {
  it("releases a queued change superseded by an opposite projected value and requests authoritative refresh", async () => {
    const { confirmations, refresh, settled, pending } = fixture();
    confirmations.add("fixture-node", true, "epoch:1");
    expect(pending()["fixture-node"]).toEqual({
      desired: true,
      baselineCursor: "epoch:1",
      deadline: Date.now() + 12_000,
    });
    confirmations.observe(snapshot("epoch:3", false));
    await vi.advanceTimersByTimeAsync(11_999);
    expect(pending()["fixture-node"]).toBeDefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(pending()).toEqual({});
    expect(refresh).toHaveBeenCalledOnce();
    expect(settled).toHaveBeenCalledExactlyOnceWith(
      "fixture-node",
      "unconfirmed",
    );
    expect(vi.getTimerCount()).toBe(0);
    confirmations.dispose();
  });

  it("confirms only from a newer matching snapshot and cancels its timeout", async () => {
    const { confirmations, refresh, settled, pending } = fixture();
    confirmations.add("fixture-node", true, "epoch:1");
    confirmations.observe(snapshot("epoch:1", true));
    expect(pending()["fixture-node"]).toBeDefined();
    confirmations.observe(snapshot("epoch:2", true));
    expect(pending()).toEqual({});
    expect(settled).toHaveBeenCalledExactlyOnceWith(
      "fixture-node",
      "confirmed",
    );
    await vi.advanceTimersByTimeAsync(20_000);
    expect(refresh).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
    confirmations.dispose();
  });

  it("cancels timers on disposal and ignores receipts completing after unmount", async () => {
    const { confirmations, refresh, settled } = fixture();
    confirmations.add("fixture-node", true, "epoch:1");
    confirmations.dispose();
    confirmations.add("fixture-node", false, "epoch:2");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(refresh).not.toHaveBeenCalled();
    expect(settled).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });
});

it("requires a same-epoch advance and accepts a bounded workspace observation", () => {
  const { confirmations, settled, pending } = fixture();
  confirmations.add("fixture-node", true, "epoch:9007199254740992");
  for (const cursor of [
    "epoch:9007199254740991",
    "epoch:9007199254740992",
    "other:9999999999999999999",
    "epoch:bad",
    "epoch:7:extra",
  ]) {
    confirmations.observe(snapshot(cursor, true));
    expect(pending()["fixture-node"]).toBeDefined();
  }
  confirmations.observe({ cursor: "epoch:9007199254740993", nodes: [] });
  expect(pending()["fixture-node"]).toBeDefined();
  confirmations.observe({
    cursor: "epoch:9007199254740993",
    nodes: [{ id: "fixture-node", watched: true }],
  });
  expect(settled).toHaveBeenCalledExactlyOnceWith("fixture-node", "confirmed");
  expect(pending()).toEqual({});
  confirmations.dispose();
});
