<script lang="ts">
  import { untrack } from "svelte";
  import { dayLabel } from "../../shared/format";
  import { keepFocus } from "../../shared/focus";
  import Button from "../../ui/Button.svelte";
  import { buildThreadRows } from "./grouping";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageItem from "./MessageItem.svelte";
  import { MAX_UNREAD } from "./thread";
  import { nearEnd } from "./thread-store.svelte";
  import type { MessageContext, ThreadStore } from "./thread-store-types";
  import { useThreadView } from "./thread-view.svelte";

  let {
    store,
    listId,
    now,
    context,
    highlightTerms = [],
    selectedMatchId = null,
    region = $bindable(),
  }: {
    store: ThreadStore;
    listId: string;
    now: Date;
    context: MessageContext;
    highlightTerms?: readonly string[];
    selectedMatchId?: string | null;
    region?: HTMLDivElement | undefined;
  } = $props();

  /** A reply that was on the screen this long was seen. */
  const REVIEW_MS = 1000;
  let endMarker = $state<HTMLSpanElement>();
  let knownHeight = 0;
  const threadView = useThreadView();
  const chainFocused = $derived(threadView?.chainFocused ?? false);
  const unreadLabel = $derived.by(() => {
    const count = store.conversation?.unread ?? 0;
    if (count <= 0) return "New messages";
    const shown = count >= MAX_UNREAD ? `${MAX_UNREAD}+` : String(count);
    return `New messages (${shown}) since you last read`;
  });
  const rows = $derived(
    buildThreadRows(
      threadView ? threadView.visible(store.shown) : store.shown,
      {
        firstUnreadId: store.firstNew,
        chainFocused,
      },
    ),
  );

  $effect(() => {
    store.setRegion(region);
    return () => store.setRegion(undefined);
  });

  $effect(() => {
    if (chainFocused) {
      store.setAtEnd(false);
      store.setEndMarker(undefined);
      return;
    }
    store.setEndMarker(endMarker);
    return () => store.setEndMarker(undefined);
  });

  $effect(() => {
    const list = region;
    if (!list) return;
    const moved = (): void => store.noteMoved();
    const kinds = ["keydown", "wheel", "touchmove"] as const;
    for (const kind of kinds)
      list.addEventListener(kind, moved, { passive: true });
    // When the composer grows, the scroll viewport shrinks; keep the end pinned if reading live.
    const resize = new ResizeObserver(() => {
      knownHeight = list.clientHeight;
      if (untrack(() => store.atEnd)) store.stay();
      else scrolled();
    });
    resize.observe(list);
    return () => {
      for (const kind of kinds) list.removeEventListener(kind, moved);
      resize.disconnect();
    };
  });

  const replyId = $derived(store.conversation?.replies_to_you.next_id);
  const replyShown = $derived(rows.some((row) => row.message.id === replyId));
  let visibility = $state<DocumentVisibilityState>("visible");
  /** Only the oldest reply that waits is watched, so replies are reviewed in their order. */
  $effect(() => {
    const element =
      replyShown && visibility === "visible"
        ? document.getElementById(`msg-${replyId}`)
        : null;
    if (!element) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const seen = new IntersectionObserver(
      ([entry]) => {
        clearTimeout(timer);
        if (entry?.isIntersecting)
          timer = setTimeout(() => {
            if (!element.closest("[inert]")) void store.reviewReply();
          }, REVIEW_MS);
      },
      { threshold: 0.6 },
    );
    seen.observe(element);
    return () => {
      clearTimeout(timer);
      seen.disconnect();
    };
  });

  function scrolled(): void {
    // With a new height, the distance to the end does not say that a person moved the list.
    // The resize observer then decides, in the same frame.
    if (region?.clientHeight === knownHeight)
      store.setAtEnd(!chainFocused && nearEnd(region));
  }
</script>

<svelte:document bind:visibilityState={visibility} />

<!-- svelte-ignore a11y_no_noninteractive_tabindex (a scroll region needs the keyboard) -->
<div
  class="messages-scroll"
  role="region"
  aria-labelledby={listId}
  tabindex="0"
  bind:this={region}
  onscroll={scrolled}
>
  <h2 id={listId} class="sr-only">Message history</h2>
  {#if store.state?.before}
    <Button
      pending={store.earlier}
      onclick={() => void keepFocus(() => store.loadEarlier(), [() => region])}
    >
      {store.earlier ? "Loading earlier messages…" : "Earlier messages"}
    </Button>
  {/if}
  {#if rows.length}
    <ol class="messages-items">
      {#each rows as row (row.message.id)}
        {#if row.showDayDivider}
          <li class="messages-day">{dayLabel(row.message.at, now)}</li>
        {/if}
        {#if row.showUnreadDivider}
          <li id="unread-anchor" class="messages-new">
            <MessageIcon name="clock" size="small" />
            <span>{unreadLabel}</span>
          </li>
        {/if}
        <MessageItem
          message={row.message}
          answered={row.message.reply_to
            ? store.byId.get(row.message.reply_to)
            : undefined}
          grouped={row.grouped}
          highlighted={store.highlightedId === row.message.id ||
            selectedMatchId === row.message.id}
          selectedMatch={selectedMatchId === row.message.id}
          {context}
          {highlightTerms}
          {store}
        />
      {/each}
    </ol>
    {#if store.state?.after}
      <Button
        pending={store.newer}
        onclick={() => void keepFocus(() => store.loadNewer(), [() => region])}
      >
        {store.newer ? "Loading newer messages…" : "Newer messages"}
      </Button>
    {/if}
    <span class="messages-end" bind:this={endMarker} aria-hidden="true"></span>
  {:else}
    <p class="metadata">No messages in this conversation yet.</p>
  {/if}
</div>
