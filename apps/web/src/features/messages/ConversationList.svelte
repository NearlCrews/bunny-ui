<script lang="ts">
  import { shortTime } from "../../shared/format";
  import type { Conversation } from "../../shared/messages-api";
  import { conversationTitle, previewLine } from "./labels";

  let {
    conversations,
    activeId = null,
    networkName,
    drafted,
    onnavigate,
  }: {
    conversations: readonly Conversation[];
    activeId?: string | null;
    networkName: (id: string) => string;
    /** Whether a conversation has text that was not sent. */
    drafted: (id: string) => boolean;
    onnavigate: (event: MouseEvent, path: string) => void;
  } = $props();

  const MAX_UNREAD = 100;
  const networks = $derived(
    [...new Set(conversations.map((item) => item.network_id))].sort((a, b) =>
      networkName(a).localeCompare(networkName(b)),
    ),
  );
</script>

{#each networks as network (network)}
  {#if networks.length > 1}<h2 class="messages-network">
      <bdi>{networkName(network)}</bdi>
    </h2>{/if}
  <ul class="link-rows">
    {#each conversations.filter((item) => item.network_id === network) as item (item.id)}
      <li>
        <a
          class="link-row messages-row"
          href={`/messages/${item.id}`}
          aria-current={item.id === activeId ? "page" : undefined}
          onclick={(event) => onnavigate(event, `/messages/${item.id}`)}
        >
          <strong><bdi>{conversationTitle(item)}</bdi></strong>
          {#if item.latest_at}<time class="metadata" datetime={item.latest_at}>
              {shortTime(item.latest_at, new Date())}
            </time>{/if}
          <span class="metadata messages-preview" dir="auto">
            {drafted(item.id) ? "Not sent yet" : previewLine(item)}
          </span>
          {#if item.unread}<span class="messages-unread">
              {item.unread >= MAX_UNREAD ? `${MAX_UNREAD}+` : item.unread} new
            </span>{/if}
        </a>
      </li>
    {/each}
  </ul>
{/each}
