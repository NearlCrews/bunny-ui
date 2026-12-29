import { CoalescedRefresh } from "../../shared/pending-refresh";

export type RefreshMode = "initial" | "manual" | "background";

export interface RefreshSchedulerOptions {
  run: (signal: AbortSignal, mode: RefreshMode) => Promise<void>;
  minBackgroundIntervalMs?: number;
}

export class RefreshScheduler {
  private readonly scheduler: CoalescedRefresh<RefreshMode>;

  constructor(options: RefreshSchedulerOptions) {
    this.scheduler = new CoalescedRefresh<RefreshMode>({
      execute: ({ signal, mode }) => options.run(signal, mode),
      backgroundDelay: {
        kind: "min-interval",
        intervalMs: options.minBackgroundIntervalMs ?? 500,
      },
      priorityConflict: "queue",
    });
  }

  request(mode: RefreshMode): void {
    if (mode === "background") {
      this.scheduler.requestBackground("background");
      return;
    }
    this.scheduler.requestPriority(mode, "manual");
  }

  reset(): void {
    this.scheduler.reset();
  }

  dispose(): void {
    this.scheduler.dispose();
  }
}
