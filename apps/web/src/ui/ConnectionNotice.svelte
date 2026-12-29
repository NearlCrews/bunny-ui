<script lang="ts">
  import Button from "./Button.svelte";

  let {
    state: collection,
    attentionCount = 0,
    text,
    detail = "",
    href = "",
    action = "",
    lost = false,
    onrefresh,
    onnavigate,
  }: {
    /** The state of the collection, for tests and for styles. */
    state: string;
    attentionCount?: number;
    /** Empty while everything works. */
    text: string;
    detail?: string;
    href?: string;
    action?: string;
    /** Something needs a look, so the notice has the mark for it. */
    lost?: boolean;
    onrefresh?: () => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  let box = $state<DOMRectReadOnly>();
  let textHeight = $state(0);
  /** In a tiny window the notice scrolls. Without a control of its own, a keyboard reaches it only
      when it takes the focus itself. */
  const reachable = $derived(
    Boolean(
      text && box && textHeight > box.height + 1 && !action && !onrefresh,
    ),
  );
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
<div
  bind:contentRect={box}
  role={reachable ? "group" : undefined}
  aria-label={reachable ? "Connection" : undefined}
  tabindex={reachable ? 0 : undefined}
  class={["connection-notice", { "connection-lost": lost }]}
  data-collection-state={collection}
  data-attention-count={attentionCount}
>
  <div role="status" bind:offsetHeight={textHeight}>
    {#if text}
      <p class="connection-text">{text}</p>
      {#if detail}<p class="metadata">{detail}</p>{/if}
    {/if}
  </div>
  {#if text && action}<a {href} onclick={(event) => onnavigate(event, href)}>
      {action}
    </a>{/if}
  {#if text && onrefresh}<Button variant="quiet" onclick={onrefresh}>
      Refresh now
    </Button>{/if}
</div>
