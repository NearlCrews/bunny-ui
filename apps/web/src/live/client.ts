import { isUnauthorized } from "../shared/api";
import {
  CoalescedRefresh,
  LIVE_BACKGROUND_DELAY,
  notifyRefreshRequested,
  type RefreshReason,
} from "../shared/pending-refresh";
import type { SignOutReason, StreamMessage } from "../shared/types";
import { StreamHub, streamIO } from "./hub";
import { sessionNotices } from "./session-notices";

export interface MeshStream {
  close(): void;
  logout(reason?: SignOutReason): void;
  /**
   * An explicit refresh runs at once and also refreshes the open workspace.
   * Use `background` for timers, which wait for the shared minimum interval.
   */
  refresh(reason?: RefreshReason): void;
}

export function connectMeshStream(
  receive: (message: StreamMessage) => void,
): MeshStream {
  let active = true;
  let workerFailed = false;
  let worker: SharedWorker | null = null;
  let fallback: StreamHub | null = null;
  let unsubscribe: (() => void) | null = null;
  let heartbeat: ReturnType<typeof setInterval> | undefined;
  const channel = sessionNotices((reason) => {
    worker?.port.postMessage({ type: "logout", reason });
    fallback?.signOut(reason);
    deliver({ type: "signed-out", reason });
    release();
  });
  const deliver = (message: StreamMessage): void => {
    if (active) receive(message);
  };
  // Without a shared or per-tab stream, snapshots are read directly.
  const direct = new CoalescedRefresh<RefreshReason>({
    execute: ({ signal }) => readDirectly(signal),
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "queue",
  });

  async function readDirectly(signal: AbortSignal): Promise<void> {
    try {
      const snapshot = await streamIO.snapshot(signal);
      if (!signal.aborted) deliver({ type: "snapshot", snapshot });
    } catch (error) {
      if (signal.aborted) return;
      if (isUnauthorized(error))
        deliver({ type: "signed-out", reason: "expired" });
      else
        deliver({
          type: "state",
          state: "unavailable",
          detail: "BunnyUI could not refresh. Try again.",
        });
    }
  }

  function release(): void {
    direct.reset();
    clearInterval(heartbeat);
    heartbeat = undefined;
    if (worker) {
      try {
        worker.port.postMessage({ type: "unsubscribe" });
      } catch {
        /* The remote worker may already have failed. */
      }
      worker.port.close();
    }
    worker = null;
    unsubscribe?.();
    unsubscribe = null;
    fallback = null;
  }

  function attach(): void {
    if (!active || worker || fallback) return;
    if (typeof SharedWorker !== "undefined" && !workerFailed) {
      try {
        worker = new SharedWorker(
          new URL("./events.worker.ts", import.meta.url),
          { type: "module", name: "bunny-ui-events-v1" },
        );
        worker.port.onmessage = (event: MessageEvent<StreamMessage>) =>
          deliver(event.data);
        worker.port.start();
        worker.port.postMessage({ type: "subscribe" });
        heartbeat = setInterval(
          () => worker?.port.postMessage({ type: "heartbeat" }),
          15_000,
        );
        // This page then reads by itself, like a browser without shared workers.
        worker.onerror = () => {
          workerFailed = true;
          release();
          attach();
        };
        return;
      } catch {
        release();
      }
    }
    if (
      location.protocol === "https:" ||
      location.hostname === "localhost" ||
      location.hostname === "127.0.0.1"
    ) {
      fallback = new StreamHub(streamIO);
      unsubscribe = fallback.subscribe(deliver);
    } else {
      deliver({
        type: "state",
        state: "unavailable",
        detail:
          "Live updates need an address that starts with https. You can still refresh by hand.",
      });
      direct.requestPriority("explicit");
    }
  }

  const onPageHide = (): void => release();
  const onPageShow = (): void => attach();
  window.addEventListener("pagehide", onPageHide);
  window.addEventListener("pageshow", onPageShow);
  attach();
  return {
    refresh(reason = "explicit") {
      if (!active) return;
      const background = reason === "background";
      if (worker) worker.port.postMessage({ type: "refresh", mode: reason });
      else if (fallback) {
        if (background) fallback.refreshInBackground();
        else fallback.refresh();
      } else if (background) direct.requestBackground("background");
      else direct.requestPriority("explicit");
      if (!background) notifyRefreshRequested();
    },
    logout(reason = "logout") {
      channel?.postMessage({ type: "signed-out", reason });
      worker?.port.postMessage({ type: "logout", reason });
      fallback?.signOut(reason);
      deliver({ type: "signed-out", reason });
      release();
    },
    close() {
      active = false;
      release();
      direct.dispose();
      channel?.close();
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
    },
  };
}
