<script lang="ts">
  import { untrack } from "svelte";
  import { dayLabel } from "../../shared/format";
  import { keepFocus } from "../../shared/focus";
  import type { Message } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import { buildThreadRows } from "./grouping";
  import MessageItem from "./MessageItem.svelte";
  import { END_DISTANCE } from "./thread-store.svelte";
  import type { ThreadStore } from "./thread-store-types";

  let {
    store,
    listId,
    now,
    canAct,
    canCancel,
    canDelete,
    sending = false,
    radioName = "",
    overMqtt = false,
    highlightTerms = [],
    selectedMatchId = null,
    chainFocused = false,
    region = $bindable(),
    onreply,
    onreact,
    oncancel,
    ondelete,
  }: {
    store: ThreadStore;
    listId: string;
    now: Date;
    canAct: boolean;
    canCancel: boolean;
    canDelete: boolean;
    sending?: boolean;
    radioName?: string;
    overMqtt?: boolean;
    highlightTerms?: readonly string[];
    selectedMatchId?: string | null;
    chainFocused?: boolean;
    region?: HTMLDivElement | undefined;
    onreply: (message: Message) => void;
    onreact: (message: Message, emoji: string) => Promise<boolean> | void;
    oncancel: (commandId: string) => Promise<boolean> | void;
    ondelete: (target: Message) => void;
  } = $props();

  let endMarker = $state<HTMLSpanElement>();
  const rows = $derived(
    buildThreadRows(store.shown, {
      firstUnreadId: store.firstNew,
      chainFocused,
    }),
  );

  function reactionsFor(message: Message): readonly Message[] {
    const attached = (message as Message & { reactions?: Message[] }).reactions;
    return attached?.length ? attached : (store.tapbacks.get(message.id) ?? []);
  }

  $effect(() => {
    store.setRegion(region);
    return () => store.setRegion(undefined);
  });

  $effect(() => {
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
      if (untrack(() => store.atEnd)) store.stay();
    });
    resize.observe(list);
    return () => {
      for (const kind of kinds) list.removeEventListener(kind, moved);
      resize.disconnect();
    };
  });

  function scrolled(): void {
    if (!region) return;
    store.setAtEnd(
      region.scrollHeight - region.scrollTop - region.clientHeight <
        END_DISTANCE,
    );
  }
</script>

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
          <li id="unread-anchor" class="messages-new">New messages</li>
        {/if}
        <MessageItem
          message={row.message}
          answered={row.message.reply_to
            ? store.byId.get(row.message.reply_to)
            : undefined}
          tapbacks={reactionsFor(row.message)}
          grouped={row.grouped}
          highlighted={store.highlightedId === row.message.id ||
            selectedMatchId === row.message.id}
          selectedMatch={selectedMatchId === row.message.id}
          {now}
          {canAct}
          {canCancel}
          {canDelete}
          {sending}
          {radioName}
          {overMqtt}
          {highlightTerms}
          {store}
          isReacting={(emoji) => store.isReacting(row.message.id, emoji)}
          isCanceling={(commandId) => store.isCanceling(commandId)}
          reactionError={store.reactionError(row.message.id)}
          onreply={() => onreply(row.message)}
          onreact={(emoji) => onreact(row.message, emoji)}
          oncancel={(commandId) => oncancel(commandId)}
          ondelete={(target) => ondelete(target)}
          onjump={(messageId) => void store.jumpTo(messageId)}
          onannounce={(text) => store.setStatus(text)}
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
