/** The part of a snapshot or workspace result that can confirm a watch change. */
export interface WatchObservation {
  readonly cursor: string;
  readonly nodes: readonly {
    readonly id: string;
    readonly watched?: boolean;
  }[];
}

export interface PendingWatch {
  desired: boolean;
  baselineCursor: string;
  deadline: number;
}

interface ConfirmationCallbacks {
  changed(pending: Record<string, PendingWatch>): void;
  settled(id: string, result: "confirmed" | "unconfirmed"): void;
  refresh(): void;
}

const confirmationWait = 12_000;

/** Sequences have an order within one epoch. Only a restore or rebuild changes it. */
function isNewer(cursor: string, baseline: string): boolean {
  const parts = cursor.split(":"),
    before = baseline.split(":");
  if (parts.length !== 2 || before.length !== 2) return false;
  const [epoch, sequence] = parts,
    [baseEpoch, baseSequence] = before;
  if (
    !epoch ||
    epoch !== baseEpoch ||
    !sequence ||
    !baseSequence ||
    !/^\d{1,19}$/.test(sequence) ||
    !/^\d{1,19}$/.test(baseSequence)
  )
    return false;
  return BigInt(sequence) > BigInt(baseSequence);
}

export class WatchConfirmations {
  private pending = new Map<string, PendingWatch>();
  private timers = new Map<string, ReturnType<typeof setTimeout>>();
  private disposed = false;

  constructor(private readonly callbacks: ConfirmationCallbacks) {}

  add(id: string, desired: boolean, baselineCursor: string): void {
    if (this.disposed) return;
    clearTimeout(this.timers.get(id));
    this.pending.set(id, {
      desired,
      baselineCursor,
      deadline: Date.now() + confirmationWait,
    });
    this.timers.set(
      id,
      setTimeout(() => {
        this.remove(id);
        this.callbacks.refresh();
        this.callbacks.settled(id, "unconfirmed");
      }, confirmationWait),
    );
    this.publish();
  }

  /**
   * Settle the changes that a newer result shows, and report whether there were
   * any. A bounded result can omit a node, which neither confirms nor rejects.
   */
  observe({ cursor, nodes }: WatchObservation): boolean {
    let confirmed = false;
    for (const [id, pending] of this.pending) {
      if (
        isNewer(cursor, pending.baselineCursor) &&
        nodes.find((node) => node.id === id)?.watched === pending.desired
      ) {
        confirmed = true;
        this.remove(id);
        this.callbacks.settled(id, "confirmed");
      }
    }
    return confirmed;
  }

  dispose(): void {
    this.disposed = true;
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.pending.clear();
  }

  private remove(id: string): void {
    clearTimeout(this.timers.get(id));
    this.timers.delete(id);
    this.pending.delete(id);
    this.publish();
  }

  private publish(): void {
    this.callbacks.changed(Object.fromEntries(this.pending));
  }
}
