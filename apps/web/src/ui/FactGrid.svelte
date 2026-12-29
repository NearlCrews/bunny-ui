<script lang="ts">
  let { facts }: { facts: readonly (readonly [string, string])[] } = $props();
</script>

<dl class="fact-grid">
  {#each facts as [name, value], index (index)}<div>
      <dt><bdi>{name}</bdi></dt>
      <dd><bdi>{value}</bdi></dd>
    </div>{/each}
</dl>
