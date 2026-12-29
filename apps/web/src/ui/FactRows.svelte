<script lang="ts">
  import type { FactRow } from "./fact-row";
  let { facts }: { facts: readonly FactRow[] } = $props();
</script>

<dl class="fact-rows">
  {#each facts as { name, value, title, look } (name)}
    <div>
      <dt>{name}</dt>
      <dd class={{ "fact-look": look }} {title}><bdi>{value}</bdi></dd>
    </div>
  {/each}
</dl>
