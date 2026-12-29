export type BackgroundDelayPolicy =
  | { kind: "debounce"; delayMs: number }
  | { kind: "min-interval"; intervalMs: number }
  | {
      kind: "adaptive-interval";
      /** Shortest wait between a completed request and the next background one. */
      intervalMs: number;
      /** Longest wait, however slow the last request was. */
      maxIntervalMs: number;
      /** Wait this many times the last request's duration, within the limits. */
      slowdownFactor: number;
    };

/** The shared limit for expensive reads that live events trigger. */
export const LIVE_BACKGROUND_DELAY: BackgroundDelayPolicy = {
  kind: "adaptive-interval",
  intervalMs: 3_000,
  maxIntervalMs: 30_000,
  slowdownFactor: 2,
};

/** How old a relative time window can get while its event cursor is unchanged. */
export const FRESHNESS_INTERVAL_MS = 30_000;

export interface CoalescedRefreshContext<Mode extends string> {
  signal: AbortSignal;
  mode: Mode;
}

export type PriorityConflict = "abort" | "queue";

export interface CoalescedRefreshOptions<Mode extends string> {
  execute: (context: CoalescedRefreshContext<Mode>) => Promise<void> | void;
  backgroundDelay: BackgroundDelayPolicy;
  priorityConflict: PriorityConflict;
}

interface QueuedRefresh<Mode extends string> {
  priority: boolean;
  mode: Mode;
  minimumAgeMs: number;
}

function normalizePolicy(policy: BackgroundDelayPolicy): BackgroundDelayPolicy {
  switch (policy.kind) {
    case "debounce":
      return { kind: "debounce", delayMs: Math.max(0, policy.delayMs) };
    case "min-interval":
      return {
        kind: "min-interval",
        intervalMs: Math.max(0, policy.intervalMs),
      };
    case "adaptive-interval": {
      const intervalMs = Math.max(0, policy.intervalMs);
      return {
        kind: "adaptive-interval",
        intervalMs,
        maxIntervalMs: Math.max(intervalMs, policy.maxIntervalMs),
        slowdownFactor: Math.max(0, policy.slowdownFactor),
      };
    }
  }
}

export class CoalescedRefresh<Mode extends string> {
  private readonly execute: CoalescedRefreshOptions<Mode>["execute"];
  private readonly backgroundDelay: BackgroundDelayPolicy;
  private readonly priorityConflict: PriorityConflict;
  private inFlight: {
    controller: AbortController;
    generation: number;
  } | null = null;
  private queued: QueuedRefresh<Mode> | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private timerDueAt = 0;
  private lastCompletedAt: number | null = null;
  private lastDurationMs = 0;
  private generation = 0;
  private disposed = false;

  constructor(options: CoalescedRefreshOptions<Mode>) {
    this.execute = options.execute;
    this.backgroundDelay = normalizePolicy(options.backgroundDelay);
    this.priorityConflict = options.priorityConflict;
  }

  get active(): boolean {
    return this.inFlight !== null;
  }

  get pending(): boolean {
    return this.queued !== null;
  }

  requestPriority(
    mode: Mode,
    queuedMode: Mode = mode,
    conflict: PriorityConflict = this.priorityConflict,
  ): void {
    if (this.disposed) return;
    if (this.inFlight) {
      if (conflict === "queue") {
        this.queued = { priority: true, mode: queuedMode, minimumAgeMs: 0 };
        return;
      }
      this.clearTimer();
      this.queued = null;
      const token = this.abortInFlight();
      if (this.disposed || this.generation !== token) return;
      this.start(mode);
      return;
    }
    this.clearTimer();
    this.queued = null;
    this.start(mode);
  }

  /**
   * Queue the latest background work behind the delay policy. `minimumAgeMs`
   * defers it further, until the last completed result is that old. A more
   * urgent request can bring pending work forward, but never postpone it.
   */
  requestBackground(mode: Mode, minimumAgeMs = 0): void {
    if (this.disposed) return;
    const next: QueuedRefresh<Mode> = {
      priority: false,
      mode,
      minimumAgeMs: Math.min(
        minimumAgeMs,
        this.queued?.minimumAgeMs ?? minimumAgeMs,
      ),
    };
    if (this.inFlight) {
      if (!this.queued?.priority) this.queued = next;
      return;
    }
    const delay = this.nextBackgroundDelay(next.minimumAgeMs);
    if (delay === 0) {
      this.clearTimer();
      this.queued = null;
      this.start(mode);
      return;
    }
    this.queued = next;
    this.scheduleBackground(delay);
  }

  reset(): void {
    this.clearTimer();
    this.queued = null;
    this.lastCompletedAt = null;
    this.lastDurationMs = 0;
    this.abortInFlight();
  }

  dispose(): void {
    this.disposed = true;
    this.reset();
  }

  private abortInFlight(): number {
    this.generation += 1;
    const token = this.generation;
    const current = this.inFlight;
    this.inFlight = null;
    current?.controller.abort();
    return token;
  }

  private clearTimer(): void {
    if (this.timer !== undefined) {
      clearTimeout(this.timer);
      this.timer = undefined;
    }
  }

  private nextBackgroundDelay(minimumAgeMs: number): number {
    const policy = this.backgroundDelay;
    switch (policy.kind) {
      case "debounce":
        return Math.max(policy.delayMs, this.untilAge(minimumAgeMs));
      case "min-interval":
        return this.untilAge(Math.max(policy.intervalMs, minimumAgeMs));
      case "adaptive-interval": {
        const interval = Math.min(
          policy.maxIntervalMs,
          Math.max(
            policy.intervalMs,
            this.lastDurationMs * policy.slowdownFactor,
          ),
        );
        return this.untilAge(Math.max(interval, minimumAgeMs));
      }
    }
  }

  private untilAge(ageMs: number): number {
    if (this.lastCompletedAt === null) return 0;
    // A clock that moves backward must not extend the wait past the interval.
    const elapsed = Math.max(0, Date.now() - this.lastCompletedAt);
    return Math.max(0, ageMs - elapsed);
  }

  private scheduleBackground(delay: number): void {
    if (this.disposed || this.inFlight) return;
    const dueAt = Date.now() + delay;
    if (this.timer !== undefined && this.timerDueAt <= dueAt) return;
    this.clearTimer();
    this.timerDueAt = dueAt;
    this.timer = setTimeout(() => {
      this.timer = undefined;
      if (this.disposed || this.inFlight || !this.queued) return;
      const next = this.queued;
      this.queued = null;
      this.start(next.mode);
    }, delay);
  }

  private start(mode: Mode): void {
    if (this.disposed || this.inFlight) return;
    this.clearTimer();
    const controller = new AbortController();
    const generation = ++this.generation;
    const startedAt = Date.now();
    this.inFlight = { controller, generation };
    let task: Promise<void>;
    try {
      task = Promise.resolve(this.execute({ signal: controller.signal, mode }));
    } catch {
      task = Promise.resolve();
    }
    void task
      .catch(() => undefined)
      .finally(() => {
        if (this.inFlight?.generation !== generation) return;
        this.inFlight = null;
        this.lastCompletedAt = Date.now();
        this.lastDurationMs = Math.max(0, this.lastCompletedAt - startedAt);
        if (this.disposed || !this.queued) return;
        const next = this.queued;
        this.queued = null;
        if (next.priority) {
          this.start(next.mode);
        } else {
          this.requestBackground(next.mode, next.minimumAgeMs);
        }
      });
  }
}

export type RefreshReason = "explicit" | "background";

export interface RefreshContext {
  signal: AbortSignal;
  reason: RefreshReason;
}

export interface PendingRefreshOptions {
  debounceMs?: number;
  /** Replaces the debounce with another background delay policy. */
  backgroundDelay?: BackgroundDelayPolicy;
}

export class PendingRefresh {
  private readonly scheduler: CoalescedRefresh<RefreshReason>;

  constructor(
    execute: (context: RefreshContext) => Promise<void> | void,
    options: PendingRefreshOptions = {},
  ) {
    this.scheduler = new CoalescedRefresh<RefreshReason>({
      execute: ({ signal, mode }) => execute({ signal, reason: mode }),
      backgroundDelay: options.backgroundDelay ?? {
        kind: "debounce",
        delayMs: options.debounceMs ?? 100,
      },
      priorityConflict: "abort",
    });
  }

  get active(): boolean {
    return this.scheduler.active;
  }

  get pending(): boolean {
    return this.scheduler.pending;
  }

  triggerExplicit(): void {
    this.scheduler.requestPriority("explicit");
  }

  /**
   * Refresh the current query without waiting for the background delay. Active
   * work finishes first, so repeated requests cannot starve a slow query.
   */
  triggerImmediate(): void {
    this.scheduler.requestPriority("background", "background", "queue");
  }

  triggerBackground(minimumAgeMs = 0): void {
    this.scheduler.requestBackground("background", minimumAgeMs);
  }

  cancel(): void {
    this.scheduler.reset();
  }

  dispose(): void {
    this.scheduler.dispose();
  }
}

/**
 * Why a refresh was requested. An `observation` refresh asks for newer data, so
 * a reader that follows the event cursor can ignore it. An `authentication`
 * refresh follows a resumed sign-in, so reads that failed must run again even
 * when the cursor is unchanged.
 */
export type RefreshPurpose = "observation" | "authentication";

type RefreshListener = (purpose: RefreshPurpose) => void;

const refreshListeners = new Set<RefreshListener>();

/** Observe explicit refresh requests, whose snapshot can keep the same cursor. */
export function onRefreshRequested(listener: RefreshListener): () => void {
  refreshListeners.add(listener);
  return () => {
    refreshListeners.delete(listener);
  };
}

export function notifyRefreshRequested(
  purpose: RefreshPurpose = "observation",
): void {
  for (const listener of [...refreshListeners]) listener(purpose);
}
