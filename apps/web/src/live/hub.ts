import type { EventEnvelope } from "../../../../contracts/foundation-client/types.gen";
import { ApiError, readIdentity, readSnapshot } from "../shared/api";
import {
  CoalescedRefresh,
  LIVE_BACKGROUND_DELAY,
  type RefreshReason,
} from "../shared/pending-refresh";
import type { SignOutReason, Snapshot, StreamMessage } from "../shared/types";

export interface EventConnection {
  close(): void;
}
export interface EventHandlers {
  change(): void;
  messagesChanged(): void;
  resync(): void;
  expired(): void;
  opened(): void;
  error(): void;
}
export interface StreamIO {
  snapshot(signal?: AbortSignal): Promise<Snapshot>;
  authenticate(): Promise<unknown>;
  open(cursor: string, handlers: EventHandlers): EventConnection;
}

// The type requires every event in the API contract. A missing name would be ignored.
const CHANGE_EVENTS: Record<EventEnvelope["type"], true> = {
  "fixture.loaded": true,
  "node.watched": true,
  "source.observation": true,
  "source.changed": true,
  "source.health": true,
  "source.gap": true,
  "node.enrolled": true,
  "source.check.finished": true,
  "source.check.expired": true,
  "node.position.overridden": true,
  "projection.health": true,
  "storage.health": true,
  "storage.policy.changed": true,
  "rules.changed": true,
  "messages.changed": true,
};

export function openEvents(
  cursor: string,
  handlers: EventHandlers,
): EventConnection {
  const source = new EventSource(
    `/api/v1/events?after=${encodeURIComponent(cursor)}`,
  );
  source.onopen = handlers.opened;
  source.onerror = handlers.error;
  source.onmessage = handlers.change;
  for (const name of Object.keys(CHANGE_EVENTS))
    source.addEventListener(
      name,
      name === "messages.changed"
        ? () => {
            handlers.messagesChanged();
            handlers.change();
          }
        : handlers.change,
    );
  source.addEventListener("resync", handlers.resync);
  source.addEventListener("session_expired", handlers.expired);
  return { close: () => source.close() };
}

export const streamIO: StreamIO = {
  snapshot: readSnapshot,
  authenticate: readIdentity,
  open: openEvents,
};

export class StreamHub {
  private listeners = new Set<(message: StreamMessage) => void>();
  private source: EventConnection | null = null;
  private current: Snapshot | null = null;
  private state: Extract<StreamMessage, { type: "state" }> | null = null;
  private generation = 0;
  private reconnect = false;
  private connected = false;
  private connectionRevision = 0;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private readonly scheduler = new CoalescedRefresh<RefreshReason>({
    execute: ({ signal }) => this.load(signal),
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "queue",
  });

  constructor(private readonly io: StreamIO) {}

  subscribe(listener: (message: StreamMessage) => void): () => void {
    this.listeners.add(listener);
    if (this.current) listener({ type: "snapshot", snapshot: this.current });
    if (this.state) listener(this.state);
    // An active request already opens the stream and reaches this listener.
    if (!this.source && !this.scheduler.active) this.refresh(true);
    return () => {
      this.listeners.delete(listener);
      if (!this.listeners.size) this.stop();
    };
  }

  /** Read a snapshot now, or directly after the active request. */
  refresh(reconnect = false): void {
    if (!this.listeners.size) return;
    this.reconnect ||= reconnect;
    this.scheduler.requestPriority("explicit");
  }

  /** Coalesce event and periodic updates behind the shared minimum interval. */
  refreshInBackground(): void {
    if (!this.listeners.size) return;
    this.scheduler.requestBackground("background");
  }

  signOut(reason: SignOutReason = "expired"): void {
    this.stop();
    this.emit({ type: "signed-out", reason });
  }

  private emit(message: StreamMessage): void {
    if (message.type === "state") this.state = message;
    for (const listener of this.listeners) listener(message);
  }

  private stop(): void {
    this.generation += 1;
    this.source?.close();
    this.connectionRevision += 1;
    this.source = null;
    this.connected = false;
    this.current = null;
    this.state = null;
    this.reconnect = false;
    this.scheduler.reset();
    clearTimeout(this.retry);
    this.retry = undefined;
  }

  private retryLater(): void {
    if (this.retry || !this.listeners.size) return;
    this.retry = setTimeout(() => {
      this.retry = undefined;
      this.refresh(true);
    }, 3_000);
  }

  private async checkSession(generation: number): Promise<void> {
    if (generation !== this.generation || !this.listeners.size) return;
    this.emit({
      type: "state",
      state: "reconnecting",
      detail: "Connecting again. You still see the last data.",
    });
    this.connected = false;
    try {
      await this.io.authenticate();
    } catch (error) {
      if (generation !== this.generation) return;
      if (error instanceof ApiError && error.status === 401) {
        this.signOut();
        return;
      }
    }
    if (generation === this.generation) this.retryLater();
  }

  private async load(signal: AbortSignal): Promise<void> {
    const generation = this.generation;
    if (!this.connected || this.reconnect || !this.source)
      this.emit({
        type: "state",
        state: "connecting",
        detail: "Loading the latest data.",
      });
    // A listener can release the last subscription while it handles that state.
    if (signal.aborted) return;
    try {
      const snapshot = await this.io.snapshot(signal);
      if (generation !== this.generation) return;
      this.current = snapshot;
      this.emit({ type: "snapshot", snapshot });
      if (generation !== this.generation) return;
      if (this.reconnect || !this.source) this.connect(snapshot.cursor);
      else if (this.connected)
        this.emit({
          type: "state",
          state: "connected",
          detail: "Connected. The data is current.",
        });
    } catch (error) {
      if (generation !== this.generation) return;
      if (error instanceof ApiError && error.status === 401) this.signOut();
      else {
        this.emit({
          type: "state",
          state: "unavailable",
          detail:
            "BunnyUI could not refresh, and is connecting again. You still see the last data.",
        });
        this.retryLater();
      }
    }
  }

  private connect(cursor: string): void {
    this.reconnect = false;
    this.source?.close();
    const generation = this.generation;
    const connectionRevision = ++this.connectionRevision;
    const isCurrent = (): boolean =>
      generation === this.generation &&
      connectionRevision === this.connectionRevision;
    this.source = this.io.open(cursor, {
      change: () => {
        if (isCurrent()) this.refreshInBackground();
      },
      messagesChanged: () => {
        if (isCurrent()) this.emit({ type: "messages-changed" });
      },
      resync: () => {
        if (!isCurrent()) return;
        this.source?.close();
        this.connectionRevision += 1;
        this.source = null;
        this.connected = false;
        this.refresh(true);
      },
      expired: () => {
        if (isCurrent()) this.signOut();
      },
      opened: () => {
        if (!isCurrent()) return;
        this.connected = true;
        clearTimeout(this.retry);
        this.retry = undefined;
        this.emit({
          type: "state",
          state: "connected",
          detail: "Connected.",
        });
      },
      error: () => {
        if (isCurrent()) void this.checkSession(generation);
      },
    });
  }
}
