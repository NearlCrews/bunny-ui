import { ApiError, errorMessage, isUnauthorized, MutationKey } from "./api";
import {
  type Attention,
  type AttentionItem,
  attentionApi,
} from "./attention-api";
import { CoalescedRefresh, LIVE_BACKGROUND_DELAY } from "./pending-refresh";

export type AttentionState = ReturnType<typeof createAttention>;

/** What needs a look. The places show the count, and the alerts page the list. */
export function createAttention(onexpired: () => void) {
  const keys = new MutationKey();
  let current = $state.raw<Attention | null>(null);
  let pending = $state("");
  let error = $state("");
  let failed = $state(false);

  function report(failure: unknown): void {
    if (isUnauthorized(failure)) onexpired();
    else error = errorMessage(failure);
  }

  function accept(next: Attention): void {
    current = next;
    failed = false;
  }

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "queue",
    execute: async ({ signal }) => {
      try {
        const next = await attentionApi.attention(signal);
        if (signal.aborted) return;
        accept(next);
        error = "";
      } catch (failure) {
        if (signal.aborted) return;
        failed = true;
        report(failure);
      }
    },
  });

  return {
    get current() {
      return current;
    },
    get pending() {
      return pending;
    },
    get error() {
      return error;
    },
    get failed() {
      return failed;
    },
    /** Names what is open or unknown. It is empty only after a read found nothing. */
    get summary(): string {
      if (!current) return failed ? "could not load" : "loading";
      const count = current.total;
      const items = count
        ? `${count} ${count === 1 ? "needs" : "need"} a look`
        : "";
      if (!failed) return items;
      return `${items && `${items}, `}could not update`;
    },
    update: () => refresh.requestBackground("all"),
    dispose: () => refresh.dispose(),
    async dismiss(item: AttentionItem): Promise<void> {
      pending = item.id;
      error = "";
      try {
        accept(await attentionApi.acknowledge(item.id, keys.forBody(item.id)));
        keys.reset();
      } catch (failure) {
        // Another session can dismiss the notice first.
        if (failure instanceof ApiError && failure.status === 404)
          refresh.requestPriority("all");
        else report(failure);
      } finally {
        pending = "";
      }
    },
  };
}
