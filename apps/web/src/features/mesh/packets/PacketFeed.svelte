<script lang="ts">
  import { onMount, untrack } from "svelte";
  import type { MovementPage } from "../../../../../../contracts/foundation-client/types.gen";
  import { errorMessage, isUnauthorized, request } from "../../../shared/api";
  import {
    onRefreshRequested,
    PendingRefresh,
  } from "../../../shared/pending-refresh";
  import type { Snapshot } from "../../../shared/types";
  import { mergeMovements } from "./feed";
  import type { PacketView } from "./packet-view.svelte";

  let {
    view,
    snapshot,
    paused,
    onexpired,
  }: {
    view: PacketView;
    /** Each new one says that something can have changed. */
    snapshot: Snapshot | null;
    paused: boolean;
    onexpired: () => void;
  } = $props();

  let cursor = "";
  /** What arrived during a pause or behind another window is not played later. */
  let missed = false;
  let hidden = $state(document.visibilityState === "hidden");
  const resting = $derived(paused || hidden);

  const reader = new PendingRefresh(
    async ({ signal }) => {
      try {
        const page = await request<MovementPage>(
          `/workspace/movements${cursor ? `?after=${encodeURIComponent(cursor)}` : ""}`,
          { signal },
        );
        if (signal.aborted) return;
        cursor = page.cursor;
        const { movements, arrivals } = mergeMovements(
          view.movements ?? [],
          page,
        );
        view.show(
          movements,
          new Map([
            ...view.names,
            ...page.nodes.map(({ id, name }) => [id, name] as const),
          ]),
          page.cursor,
        );
        if (!missed && arrivals.length) view.announce(arrivals, page.truncated);
        missed = false;
      } catch (error) {
        if (signal.aborted) return;
        if (isUnauthorized(error)) onexpired();
        else view.failure = errorMessage(error);
      }
    },
    {
      backgroundDelay: {
        kind: "adaptive-interval",
        intervalMs: 2_000,
        maxIntervalMs: 30_000,
        slowdownFactor: 2,
      },
    },
  );

  $effect(() => {
    void snapshot;
    if (resting) {
      missed = true;
      untrack(() => reader.cancel());
    } else untrack(() => reader.triggerBackground());
  });

  onMount(() => {
    const change = (): void => {
      hidden = document.visibilityState === "hidden";
    };
    document.addEventListener("visibilitychange", change);
    const stop = onRefreshRequested(() => {
      if (!resting) reader.triggerImmediate();
    });
    return () => {
      document.removeEventListener("visibilitychange", change);
      stop();
      reader.dispose();
    };
  });
</script>
