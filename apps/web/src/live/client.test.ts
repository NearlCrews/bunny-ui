import { afterEach, describe, expect, it, vi } from "vitest";
import { onUnauthorized } from "../shared/api";
import { onRefreshRequested } from "../shared/pending-refresh";
import type { StreamMessage } from "../shared/types";
import { connectMeshStream } from "./client";

async function settle(): Promise<void> {
  for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("manual stream refresh fallback", () => {
  it("notifies session expiry on HTTP 401 instead of a generic unavailable error", async () => {
    const listeners = new Map<string, () => void>();
    vi.stubGlobal("SharedWorker", undefined);
    vi.stubGlobal("BroadcastChannel", undefined);
    vi.stubGlobal("location", {
      protocol: "http:",
      hostname: "mesh-lan.example.invalid",
    });
    vi.stubGlobal("window", {
      addEventListener(name: string, handler: () => void) {
        listeners.set(name, handler);
      },
      removeEventListener(name: string) {
        listeners.delete(name);
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: "auth_required",
            detail: "Sign in again.",
          }),
          { status: 401 },
        ),
      ),
    );

    const unauthorized = vi.fn();
    const stopUnauthorized = onUnauthorized(unauthorized);
    const messages: StreamMessage[] = [];
    const stream = connectMeshStream((message) => messages.push(message));
    try {
      expect(messages.at(-1)).toMatchObject({
        type: "state",
        state: "unavailable",
      });

      stream.refresh();
      await settle();

      expect(unauthorized).toHaveBeenCalledOnce();
      expect(messages.at(-1)).toEqual({
        type: "signed-out",
        reason: "expired",
      });
    } finally {
      stream.close();
      stopUnauthorized();
    }
  });
});

describe("refresh reasons", () => {
  function stubBrowser(sharedWorker: unknown): void {
    vi.stubGlobal("SharedWorker", sharedWorker);
    vi.stubGlobal("BroadcastChannel", undefined);
    vi.stubGlobal("location", {
      protocol: "http:",
      hostname: "mesh-lan.example.invalid",
    });
    vi.stubGlobal("window", {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
  }

  it("passes the reason to the worker and announces only explicit refreshes", () => {
    const postMessage = vi.fn();
    stubBrowser(
      class {
        port = { postMessage, start: vi.fn(), close: vi.fn() };
      },
    );
    const requested = vi.fn();
    const stopRequested = onRefreshRequested(requested);
    const stream = connectMeshStream(() => {});
    try {
      stream.refresh("background");
      expect(postMessage).toHaveBeenLastCalledWith({
        type: "refresh",
        mode: "background",
      });
      expect(requested).not.toHaveBeenCalled();

      stream.refresh();
      expect(postMessage).toHaveBeenLastCalledWith({
        type: "refresh",
        mode: "explicit",
      });
      expect(requested).toHaveBeenCalledOnce();
    } finally {
      stream.close();
      stopRequested();
    }
    postMessage.mockClear();
    stream.refresh();
    expect(postMessage).not.toHaveBeenCalled();
  });

  it("reads by itself when the shared worker cannot start", async () => {
    let fail: (() => void) | undefined;
    let started = 0;
    stubBrowser(
      class {
        port = { postMessage: vi.fn(), start: vi.fn(), close: vi.fn() };
        constructor() {
          started += 1;
        }
        set onerror(handler: () => void) {
          fail = handler;
        }
      },
    );
    const read = vi
      .fn<typeof fetch>()
      .mockImplementation(() => Promise.resolve(Response.json({ cursor: 7 })));
    vi.stubGlobal("fetch", read);
    const messages: StreamMessage[] = [];
    const stream = connectMeshStream((message) => messages.push(message));
    try {
      fail?.();
      await vi.waitFor(() =>
        expect(messages.at(-1)).toMatchObject({ type: "snapshot" }),
      );
      stream.refresh();
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
      expect(started).toBe(1);
    } finally {
      stream.close();
    }
  });

  it("does not overlap direct reads and aborts the active one on close", () => {
    stubBrowser(undefined);
    const signals: Array<AbortSignal | null | undefined> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>((_input, init) => {
        signals.push(init?.signal);
        return new Promise(() => {});
      }),
    );
    const stream = connectMeshStream(() => {});
    stream.refresh("background");
    stream.refresh("background");
    stream.refresh();
    expect(signals).toHaveLength(1);
    expect(signals[0]?.aborted).toBe(false);
    stream.close();
    expect(signals[0]?.aborted).toBe(true);
  });
});
