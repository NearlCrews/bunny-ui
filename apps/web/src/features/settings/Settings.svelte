<script lang="ts">
  import Advanced from "../../ui/Advanced.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";

  interface Row {
    title: string;
    detail: string;
    href: string;
  }

  let {
    rows,
    advanced,
    open = $bindable(false),
    onnavigate,
  }: {
    rows: readonly Row[];
    advanced: readonly Row[];
    open?: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
</script>

{#snippet list(items: readonly Row[], label: string)}
  <ul class="link-rows" aria-label={label}>
    {#each items as item (item.href)}<LinkRow {...item} {onnavigate} />{/each}
  </ul>
{/snippet}

<h1 id="page-heading" tabindex="-1">Settings</h1>
{@render list(rows, "Settings")}
<Advanced label="Advanced: expert views, rules, and sharing" bind:open>
  {@render list(advanced, "Advanced settings")}
</Advanced>
