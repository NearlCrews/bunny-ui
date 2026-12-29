import type { SignOutReason, StreamMessage } from "../shared/types";
import type { StreamHub } from "./hub";

/** A port without a heartbeat for this long loses its subscription. */
export const PORT_LEASE_MS = 180_000;
export const PORT_SWEEP_MS = 60_000;

export interface ClientPort {
  postMessage(message: StreamMessage): void;
  close(): void;
}

export interface PortClient {
  receive(data: unknown): void;
  close(): void;
}

export type PortHub = Pick<
  StreamHub,
  "subscribe" | "refresh" | "refreshInBackground" | "signOut"
>;

interface PortRecord {
  readonly port: ClientPort;
  /** The sign-in period that this port last subscribed in. */
  session: number;
  seen: number;
  closed: boolean;
  unsubscribe: () => void;
}

interface PortCommand {
  type: unknown;
  mode?: unknown;
  reason?: unknown;
}

const unsubscribed = (): void => {};

function commandFrom(data: unknown): PortCommand | null {
  return data && typeof data === "object" && "type" in data ? data : null;
}

/**
 * Lease one hub subscription to each connected tab.
 *
 * A suspended tab cannot send heartbeats, so its lease expires. The sweep only
 * unsubscribes it: the port stays open and is no longer referenced here, so a
 * closed tab can be collected and a resumed tab can subscribe again. A tab that
 * missed a sign-out is told about it, and never joins the next session.
 */
export class WorkerPorts {
  private readonly active = new Set<PortRecord>();
  private sweepTimer: ReturnType<typeof setInterval> | undefined;
  private session = 0;
  private lastLogoutSession = 0;

  constructor(private readonly hub: PortHub) {}

  get subscribedCount(): number {
    return this.active.size;
  }

  connect(port: ClientPort): PortClient {
    const record: PortRecord = {
      port,
      session: this.session,
      seen: Date.now(),
      closed: false,
      unsubscribe: unsubscribed,
    };
    return {
      receive: (data) => this.receive(record, data),
      close: () => this.close(record),
    };
  }

  private receive(record: PortRecord, data: unknown): void {
    const command = commandFrom(data);
    if (!command || record.closed) return;
    switch (command.type) {
      case "subscribe":
        this.subscribe(record);
        break;
      case "heartbeat":
        if (this.active.has(record)) record.seen = Date.now();
        else this.resume(record, true);
        break;
      case "refresh": {
        const background = command.mode === "background";
        if (this.active.has(record)) {
          record.seen = Date.now();
          this.refresh(background);
        } else this.resume(record, background);
        break;
      }
      case "logout":
        // A late notice from an earlier session cannot end the current one.
        if (record.session === this.session)
          this.signOut(command.reason === "logout" ? "logout" : "expired");
        break;
      case "unsubscribe":
        this.close(record);
        break;
    }
  }

  private refresh(background: boolean): void {
    if (background) this.hub.refreshInBackground();
    else this.hub.refresh();
  }

  private subscribe(record: PortRecord): void {
    record.seen = Date.now();
    if (this.active.has(record)) return;
    record.session = this.session;
    this.active.add(record);
    const unsubscribe = this.hub.subscribe((update) =>
      this.deliver(record, update),
    );
    // The first synchronous delivery can fail and close the port.
    if (!this.active.has(record)) {
      unsubscribe();
      return;
    }
    record.unsubscribe = unsubscribe;
    this.sweepTimer ??= setInterval(() => this.sweep(), PORT_SWEEP_MS);
  }

  private resume(record: PortRecord, background: boolean): void {
    if (record.session !== this.session) {
      this.post(record, {
        type: "signed-out",
        reason: this.lastLogoutSession > record.session ? "logout" : "expired",
      });
      return;
    }
    // The first subscriber starts a new snapshot. Later ones receive the cached
    // snapshot at once and need a refresh to replace it.
    const joining = this.active.size > 0;
    this.subscribe(record);
    if (joining) this.refresh(background);
  }

  private deliver(record: PortRecord, update: StreamMessage): void {
    if (update.type !== "signed-out") {
      this.post(record, update);
      return;
    }
    if (record.session === this.session) this.endSession(update.reason);
    this.release(record);
    this.post(record, update);
  }

  private post(record: PortRecord, message: StreamMessage): void {
    try {
      record.port.postMessage(message);
    } catch {
      this.close(record);
    }
  }

  private signOut(reason: SignOutReason): void {
    this.endSession(reason);
    this.hub.signOut(reason);
  }

  private endSession(reason: SignOutReason): void {
    this.session += 1;
    if (reason === "logout") this.lastLogoutSession = this.session;
  }

  private sweep(): void {
    const now = Date.now();
    for (const record of [...this.active])
      if (now - record.seen > PORT_LEASE_MS) this.release(record);
  }

  private release(record: PortRecord): void {
    if (!this.active.delete(record)) return;
    record.unsubscribe();
    record.unsubscribe = unsubscribed;
    if (!this.active.size) {
      clearInterval(this.sweepTimer);
      this.sweepTimer = undefined;
    }
  }

  private close(record: PortRecord): void {
    if (record.closed) return;
    record.closed = true;
    this.release(record);
    record.port.close();
  }
}
