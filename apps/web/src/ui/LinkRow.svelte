<script lang="ts">
  import type { Snippet } from "svelte";

  let {
    id,
    title,
    detail = "",
    href,
    onnavigate,
    children,
  }: {
    /** Takes the focus back when the page of this row closes. */
    id?: string;
    title: string;
    detail?: string;
    href: string;
    onnavigate: (event: MouseEvent, href: string) => void;
    /** More lines under the detail. */
    children?: Snippet;
  } = $props();
</script>

<li>
  <a {id} class="link-row" {href} onclick={(event) => onnavigate(event, href)}>
    <strong>{title}</strong>
    {#if detail}<span class="metadata">{detail}</span>{/if}
    {@render children?.()}
  </a>
</li>
