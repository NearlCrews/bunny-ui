<script lang="ts">
  import type { Snapshot } from "../../shared/types";
  import AddConnection from "./AddConnection.svelte";
  import Connections from "./Connections.svelte";

  let {
    step,
    snapshot,
    canManage,
    offerDevices,
    onnavigate,
    onvisit,
  }: {
    /** The open step of adding a connection. Null shows the list. */
    step: string | null;
    snapshot: Snapshot | null;
    canManage: boolean;
    /** BunnyUI has no address for other devices yet, and could get one. */
    offerDevices: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
  } = $props();
</script>

{#if step === null}
  <Connections {snapshot} {canManage} {onnavigate} />
{:else}
  <AddConnection
    {step}
    radios={snapshot?.bounds?.total_nodes ?? snapshot?.nodes.length ?? 0}
    {offerDevices}
    {onnavigate}
    {onvisit}
  />
{/if}
