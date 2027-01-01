<script lang="ts">
  import { onDestroy } from "svelte";
  import { shortTime } from "../../shared/format";
  import type { Conversation } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import { createMinuteClock } from "./clock.svelte";
  import { conversationTitle, previewLine } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import type { ListFilter } from "./session";

  let {
    conversations,
    activeId = null,
    unreadTotal,
    filter = $bindable<ListFilter>("all"),
    subHeading = false,
    hasMore = false,
    loadingMore = false,
    networkName,
    drafted,
    onnavigate,
    onloadmore,
  }: {
    conversations: readonly Conversation[];
    activeId?: string | null;
    unreadTotal: number;
    filter: ListFilter;
    subHeading?: boolean;
    hasMore?: boolean;
    loadingMore?: boolean;
    networkName: (id: string) => string;
    /** Whether a conversation has text that was not sent. */
    drafted: (id: string) => boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
    onloadmore?: () => void;
  } = $props();

  const MAX_UNREAD = 100;
  const MAX_UNREAD_TOTAL = 1000;
  const clock = createMinuteClock();
  onDestroy(() => clock.dispose());

  const isForYou = (item: Conversation): boolean =>
    item.peer_wrote_last || item.unread_replies_to_own > 0;

  const forYouCount = $derived(conversations.filter(isForYou).length);
  const unreadLabel = $derived(
    unreadTotal >= MAX_UNREAD_TOTAL
      ? "1,000+"
      : unreadTotal.toLocaleString("en-US"),
  );
  const filters = $derived<Array<{ key: ListFilter; label: string }>>([
    { key: "all", label: "All" },
    { key: "unread", label: `Unread (${unreadLabel})` },
    {
      key: "foryou",
      label: `For you (${forYouCount.toLocaleString("en-US")})`,
    },
    { key: "direct", label: "Direct" },
  ]);

  const filtered = $derived.by(() => {
    switch (filter) {
      case "unread":
        return conversations.filter((item) => item.unread > 0);
      case "foryou":
        return conversations.filter(isForYou);
      case "direct":
        return conversations.filter((item) => item.kind === "direct");
      default:
        return conversations;
    }
  });

  const grouped = $derived(filter === "all" || filter === "foryou");
  const forYouItems = $derived(grouped ? filtered.filter(isForYou) : []);
  const restItems = $derived(
    grouped ? filtered.filter((item) => !isForYou(item)) : filtered,
  );
  const networkGroups = $derived(
    [...new Set(restItems.map((item) => item.network_id))]
      .sort((a, b) => networkName(a).localeCompare(networkName(b)))
      .map((id) => ({
        id,
        name: networkName(id),
        items: restItems.filter((item) => item.network_id === id),
      })),
  );
</script>

{#snippet groupHeading(label: string, count?: number)}
  <div class="messages-group-head">
    {#if subHeading}
      <h3 class="messages-network"><bdi>{label}</bdi></h3>
    {:else}
      <h2 class="messages-network"><bdi>{label}</bdi></h2>
    {/if}
    {#if count !== undefined}
      <span class="metadata">{count}</span>
    {/if}
  </div>
{/snippet}

{#snippet rowList(items: readonly Conversation[])}
  <ul class="link-rows">
    {#each items as item (item.id)}
      <li>
        <a
          class="link-row messages-row"
          href={`/messages/${item.id}`}
          aria-current={item.id === activeId ? "page" : undefined}
          onclick={(event) => onnavigate(event, `/messages/${item.id}`)}
        >
          <span class="messages-row-top">
            <span class="messages-row-name">
              <MessageIcon
                name={item.kind === "channel" ? "hash" : "person"}
                size="small"
              />
              <strong><bdi>{conversationTitle(item)}</bdi></strong>
            </span>
            {#if item.latest_at}
              <time class="metadata" datetime={item.latest_at}>
                {shortTime(item.latest_at, clock.now)}
              </time>
            {/if}
          </span>
          <span class="messages-row-tags">
            {#if item.peer_wrote_last}
              <span class="messages-tag messages-tag-attention">
                Wrote to you last
              </span>
            {:else if item.unread_replies_to_own > 0}
              <span class="messages-tag messages-tag-attention">
                Replied to your message
              </span>
            {/if}
            <span class="messages-tag">
              {item.kind === "channel" ? "Channel" : "Direct"}
            </span>
            {#if !item.stores_text}
              <span class="messages-tag">Not saving text</span>
            {/if}
            {#if drafted(item.id)}
              <span class="messages-tag messages-tag-draft">Draft saved</span>
            {/if}
          </span>
          <span class="messages-row-bottom">
            <span class="metadata messages-preview" dir="auto">
              {previewLine(item)}
            </span>
            {#if item.unread}
              <span class="messages-unread">
                {item.unread >= MAX_UNREAD ? `${MAX_UNREAD}+` : item.unread} new
              </span>
            {/if}
          </span>
        </a>
      </li>
    {/each}
  </ul>
{/snippet}

<div class="messages-filters" role="group" aria-label="Filter conversations">
  {#each filters as item (item.key)}
    <button
      type="button"
      class="messages-filter-btn"
      data-filter={item.key}
      aria-pressed={filter === item.key}
      onclick={() => (filter = item.key)}
    >
      {item.label}
    </button>
  {/each}
</div>

{#if !filtered.length}
  <p class="metadata messages-filter-empty">
    {#if filter === "direct"}
      No direct conversations yet.
    {:else if filter === "unread" || filter === "foryou"}
      All caught up.
    {:else}
      No conversations match this filter.
    {/if}
  </p>
{:else}
  {#if forYouItems.length}
    {@render groupHeading("For you", forYouItems.length)}
    {@render rowList(forYouItems)}
  {/if}
  {#if restItems.length}
    {#if networkGroups.length > 1}
      {#each networkGroups as group (group.id)}
        {@render groupHeading(group.name, group.items.length)}
        {@render rowList(group.items)}
      {/each}
    {:else}
      {#if forYouItems.length}
        {@render groupHeading("Other conversations", restItems.length)}
      {/if}
      {@render rowList(restItems)}
    {/if}
  {/if}
{/if}

{#if hasMore && onloadmore}
  <Button pending={loadingMore} onclick={onloadmore}>
    Load more conversations
  </Button>
{/if}
