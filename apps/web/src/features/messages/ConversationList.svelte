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

  const clock = createMinuteClock();
  onDestroy(() => clock.dispose());

  const isForYou = (item: Conversation): boolean =>
    item.peer_wrote_last || item.unread_replies_to_own > 0;

  const filters = $derived<Array<{ key: ListFilter; label: string }>>([
    { key: "all", label: "All" },
    {
      key: "unread",
      label: `Unread (${unreadTotal >= 1000 ? "1,000+" : unreadTotal.toLocaleString("en-US")})`,
    },
    {
      key: "foryou",
      label: `For you (${conversations.filter(isForYou).length.toLocaleString("en-US")})`,
    },
    { key: "direct", label: "Direct" },
  ]);

  const sections = $derived.by<
    Array<{ id: string; heading?: string; items: Conversation[] }>
  >(() => {
    const filtered =
      filter === "unread"
        ? conversations.filter((item) => item.unread > 0)
        : filter === "foryou"
          ? conversations.filter(isForYou)
          : filter === "direct"
            ? conversations.filter((item) => item.kind === "direct")
            : [...conversations];
    if (!filtered.length) return [];
    const grouped = filter === "all" || filter === "foryou";
    const forYou = grouped ? filtered.filter(isForYou) : [];
    const rest = grouped
      ? filtered.filter((item) => !isForYou(item))
      : filtered;
    const out: Array<{ id: string; heading?: string; items: Conversation[] }> =
      [];
    if (forYou.length)
      out.push({ id: "foryou", heading: "For you", items: forYou });
    if (rest.length) {
      const ids = [...new Set(rest.map((item) => item.network_id))].sort(
        (a, b) => networkName(a).localeCompare(networkName(b)),
      );
      if (ids.length > 1) {
        for (const id of ids) {
          out.push({
            id,
            heading: networkName(id),
            items: rest.filter((item) => item.network_id === id),
          });
        }
      } else {
        out.push({
          id: "rest",
          heading: forYou.length ? "Other conversations" : undefined,
          items: rest,
        });
      }
    }
    return out;
  });
</script>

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

{#if !sections.length}
  <p class="metadata messages-filter-empty">
    {filter === "direct"
      ? "No direct conversations yet."
      : filter === "unread" || filter === "foryou"
        ? "All caught up."
        : "No conversations match this filter."}
  </p>
{:else}
  {#each sections as section (section.id)}
    {#if section.heading}
      <div class="messages-group-head">
        {#if subHeading}
          <h3 class="messages-network"><bdi>{section.heading}</bdi></h3>
        {:else}
          <h2 class="messages-network"><bdi>{section.heading}</bdi></h2>
        {/if}
        <span class="metadata">{section.items.length}</span>
      </div>
    {/if}
    <ul class="link-rows">
      {#each section.items as item (item.id)}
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
                  {item.unread >= 100 ? "100+" : item.unread} new
                </span>
              {/if}
            </span>
          </a>
        </li>
      {/each}
    </ul>
  {/each}
{/if}

{#if hasMore && onloadmore}
  <Button pending={loadingMore} onclick={onloadmore}>
    Load more conversations
  </Button>
{/if}
