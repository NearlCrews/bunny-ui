<script lang="ts">
  import type { Snippet } from "svelte";
  import { withRetry } from "../../shared/with-retry";
  import Advanced from "../../ui/Advanced.svelte";
  import type { MeshState } from "./mesh-state.svelte";

  const loadForm = () => withRetry(() => import("./MapFilterForm.svelte"));
  let {
    mesh,
    label = "Filters and time",
    open = $bindable(false),
    children,
  }: {
    mesh: MeshState;
    label?: string;
    open?: boolean;
    children: Snippet;
  } = $props();
</script>

<Advanced {label} bind:open>
  {#if open}
    {#await loadForm()}
      <p class="action-status" role="status">Loading filters…</p>
    {:then { default: MapFilterForm }}
      <MapFilterForm {mesh} />
    {:catch}
      <p class="field-error" role="alert">
        The filters could not load. Reload the page.
      </p>
    {/await}
  {/if}
  {@render children()}
</Advanced>
