<script lang="ts">
  import Button from "../../ui/Button.svelte";
  import { graphEmptyWords } from "./graph-words";
  import type { MeshState } from "./mesh-state.svelte";

  let { mesh }: { mesh: MeshState } = $props();

  const words = $derived(
    mesh.data &&
      graphEmptyWords(
        mesh.data,
        mesh.activeFilterCount > 0 || mesh.explicitRange,
      ),
  );
  const open = $derived(
    words && typeof words.action === "object" ? words.action.open : null,
  );

  function clear(): void {
    mesh.clearFilters();
    // This button can go away with the filters.
    document.getElementById("page-heading")?.focus({ preventScroll: true });
  }
</script>

{#if words}
  <h2>{words.title}</h2>
  <p>{words.body}</p>
  <!-- A notice in the panel already says what to do. -->
  {#if !mesh.emptyStates?.canvasNotice}
    {#if open}
      <Button variant="primary" onclick={() => mesh.select("node", open.id)}>
        Open <bdi>{open.name}</bdi>
      </Button>
    {:else if words.action === "clear"}
      <Button variant="primary" onclick={clear} disabled={mesh.paused}>
        Clear filters
      </Button>
    {:else}
      <a class="ui-button button-primary" href="/map">Open the map</a>
    {/if}
  {/if}
{/if}
