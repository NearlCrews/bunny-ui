<script lang="ts">
  import { onDestroy } from "svelte";
  import { shortTime } from "../../shared/format";
  import type { Conversation } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import { createMinuteClock } from "./clock.svelte";
  import { conversationTitle, previewLine, repliesLabel } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageText from "./MessageText.svelte";
  import type { ListFilter } from "./session";

  let {
    conversations,
    activeId = null,
    unreadTotal,
    filter = $bindable<ListFilter>("all"),
    subHeading = false,
    hasMore = false,
    loadingMore = false,
    marking = false,
    networkName,
    drafted,
    onnavigate,
    onloadmore,
    onmarkall,
  }: {
    conversations: readonly Conversation[];
    activeId?: string | null;
    unreadTotal: number;
    filter: ListFilter;
    subHeading?: boolean;
    hasMore?: boolean;
    loadingMore?: boolean;
    marking?: boolean;
    networkName: (id: string) => string;
    /** Whether a conversation has text that was not sent. */
    drafted: (id: string) => boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
    onloadmore?: () => void;
    onmarkall: () => void;
  } = $props();

  const clock = createMinuteClock();
  onDestroy(() => clock.dispose());

  /** Replies to this person, and what came in direct conversations. */
  const forYou = (item: Conversation): number =>
    Math.max(item.replies_to_you.count, item.peer_wrote_last ? item.unread : 0);
  const notes = (item: Conversation): string =>
    [
      // Only the filter for it has to say why a conversation is there.
      filter === "foryou" ? repliesLabel(item) : "",
      drafted(item.id) ? "Draft saved" : "",
      item.stores_text ? "" : "Not saving text",
    ]
      .filter(Boolean)
      .join(" · ");
  const counted = (label: string, count: number): string =>
    count
      ? `${label} ${count >= 1000 ? "1,000+" : count.toLocaleString("en-US")}`
      : label;

  const filters = $derived<Array<[ListFilter, string]>>([
    ["all", "All"],
    ["unread", counted("Unread", unreadTotal)],
    [
      "foryou",
      counted(
        "For you",
        conversations.reduce((sum, item) => sum + forYou(item), 0),
      ),
    ],
  ]);

  const sections = $derived.by(() => {
    const shown = conversations.filter((item) =>
      filter === "unread"
        ? item.unread > 0
        : filter === "all" || forYou(item) > 0,
    );
    const ids = [...new Set(shown.map((item) => item.network_id))];
    if (ids.length < 2)
      return shown.length ? [{ heading: "", items: shown }] : [];
    return ids
      .map((id) => ({
        heading: networkName(id),
        items: shown.filter((item) => item.network_id === id),
      }))
      .sort((a, b) => a.heading.localeCompare(b.heading));
  });
</script>

<div class="messages-filters" role="group" aria-label="Filter conversations">
  {#each filters as [key, label] (key)}
    <button
      type="button"
      class="messages-filter-btn"
      data-filter={key}
      aria-pressed={filter === key}
      onclick={() => (filter = key)}
    >
      {label}
    </button>
  {/each}
</div>
{#if filter === "unread" ? unreadTotal : filter === "foryou" && conversations.some((item) => item.replies_to_you.count)}
  <div>
    <Button pending={marking} onclick={onmarkall}>Mark all read</Button>
  </div>
{/if}

{#each sections as section (section.items[0]?.network_id)}
  {#if section.heading}
    {#if subHeading}<h3 class="messages-network">
        <bdi>{section.heading}</bdi>
      </h3>{:else}<h2 class="messages-network">
        <bdi>{section.heading}</bdi>
      </h2>{/if}
  {/if}
  <ul class="link-rows messages-rows">
    {#each section.items as item (item.id)}
      <li>
        <a
          class="link-row messages-row"
          href={`/messages/${item.id}`}
          aria-current={item.id === activeId ? "page" : undefined}
          onclick={(event) => onnavigate(event, `/messages/${item.id}`)}
        >
          <span class="messages-row-line">
            <MessageIcon
              name={item.kind === "channel" ? "hash" : "person"}
              size="small"
            />
            <span class="sr-only">
              {item.kind === "channel" ? "Channel" : "Direct"}
            </span>
            <strong class="messages-row-text">
              <bdi>{conversationTitle(item)}</bdi>
            </strong>
            {#if item.latest_at}
              <time class="metadata" datetime={item.latest_at}>
                {shortTime(item.latest_at, clock.now)}
              </time>
            {/if}
          </span>
          <span class="messages-row-line">
            <span class="metadata messages-row-text" dir="auto">
              <MessageText text={previewLine(item)} network={item.network_id} />
            </span>
            {#if item.unread}
              <span class="messages-unread">
                {item.unread >= 100 ? "100+" : item.unread}
                <span class="sr-only">new</span>
              </span>
            {/if}
          </span>
          {#if notes(item)}
            <span class="metadata">{notes(item)}</span>
          {/if}
        </a>
      </li>
    {/each}
  </ul>
{:else}
  <p class="metadata">All caught up.</p>
{/each}

{#if hasMore && onloadmore}
  <Button pending={loadingMore} onclick={onloadmore}>
    Load more conversations
  </Button>
{/if}
