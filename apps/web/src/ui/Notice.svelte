<script lang="ts">
  import type { Snippet } from "svelte";
  let {
    title = "",
    tone = "info",
    children,
  }: { title?: string; tone?: "info" | "error"; children?: Snippet } = $props();
</script>

<div class={["ui-notice", { "notice-error": tone === "error" }]}>
  {#if title}<strong>{title}</strong>{/if}
  <div>{@render children?.()}</div>
</div>
