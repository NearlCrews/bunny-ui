<script lang="ts">
  import type { Snippet } from "svelte";
  import Advanced from "../../ui/Advanced.svelte";
  import type { MeshState } from "./mesh-state.svelte";

  const loadForm = () => import("./MapFilterForm.svelte");
  let {
    mesh,
    lines = false,
    label = lines ? "Filters, lines, and time" : "Filters and time",
    open = $bindable(false),
    children,
  }: {
    mesh: MeshState;
    /** This page has a picture with lines. */
    lines?: boolean;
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
      <MapFilterForm {mesh} {lines} />
    {:catch}
      <p class="field-error" role="alert">
        The filters could not load. Reload the page.
      </p>
    {/await}
  {/if}
  {@render children()}
</Advanced>
