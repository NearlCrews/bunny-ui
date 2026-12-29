<script lang="ts" generics="T extends StableListItem">
  import { type Snippet, untrack } from "svelte";
  import Button from "../../ui/Button.svelte";
  import {
    acceptStableList,
    createStableList,
    type StableListItem,
    syncStableList,
  } from "./stable-list";

  let {
    items,
    contextKey,
    noun,
    changed = "The list has changed.",
    step = 50,
    children,
  }: {
    items: readonly T[];
    /** Another key shows another list, so its rows start again. */
    contextKey: string;
    noun: string;
    /** What happened when no row is new. */
    changed?: string;
    step?: number;
    children: Snippet<[readonly T[]]>;
  } = $props();

  let limit = $state(untrack(() => step));
  let list = $state.raw(untrack(() => createStableList(items, contextKey)));

  // A row must not move while a person reads or presses it.
  $effect(() => {
    const incoming = items;
    const key = contextKey;
    untrack(() => {
      if (key !== list.contextKey) limit = step;
      list = syncStableList(list, incoming, key);
    });
  });

  const rows = $derived(list.presented.slice(0, limit));
  const more = $derived(Math.min(step, list.presented.length - rows.length));
</script>

{#if list.hasPendingChanges}
  <div class="mesh-pending-bar" data-testid="mesh-pending-updates">
    <span class="metadata">
      {list.pendingAdded
        ? `${list.pendingAdded} new ${noun}${list.pendingAdded === 1 ? "" : "s"}.`
        : changed}
    </span>
    <Button variant="quiet" onclick={() => (list = acceptStableList(list))}>
      Update the list
    </Button>
  </div>
{/if}
{@render children(rows)}
{#if more > 0}
  <Button variant="quiet" onclick={() => (limit += step)}>
    Show {more} more
  </Button>
{/if}
