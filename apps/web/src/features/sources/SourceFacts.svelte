<script lang="ts">
  import FactGrid from "../../ui/FactGrid.svelte";
  import type { FactGroup } from "./facts";

  let { groups }: { groups: readonly FactGroup[] } = $props();
  const uid = $props.id();
</script>

{#each groups as { title, facts, note }, index (title)}
  <section class="page-column" aria-labelledby={`${uid}-${index}`}>
    <h2 id={`${uid}-${index}`}>{title}</h2>
    <FactGrid {facts} />
    {#if note}<p class="metadata">{note}</p>{/if}
  </section>
{/each}
