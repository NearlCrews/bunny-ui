<script lang="ts">
  import type { Snippet } from "svelte";

  let {
    label,
    open = $bindable(false),
    summary = $bindable(),
    children,
  }: {
    /** Names what is inside. */
    label: string;
    open?: boolean;
    /** Takes the focus back when something inside goes away. */
    summary?: HTMLElement;
    children: Snippet;
  } = $props();
</script>

<details class="advanced" bind:open>
  <summary bind:this={summary}>{label}</summary>
  <div class="advanced-content">{@render children()}</div>
</details>
