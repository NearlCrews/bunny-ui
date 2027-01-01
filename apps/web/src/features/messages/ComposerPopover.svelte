<script lang="ts">
  import type { MessageSender } from "../../shared/messages-api";
  import { byteLength } from "../../shared/text-limit";
  import { reasonLabel } from "./labels";

  export type ComposerMoreTab = "emoji" | "quick" | "mention";

  export interface MentionCandidate {
    id: string;
    name: string;
    detail?: string;
  }

  export const COMPOSER_EMOJI = [
    ["👍", "Thumbs up"],
    ["👎", "Thumbs down"],
    ["❤️", "Heart"],
    ["😂", "Laughter"],
    ["‼️", "Exclamation"],
    ["❓", "Question"],
    ["✅", "Check mark"],
    ["⛵", "Sailboat"],
    ["☀️", "Sun"],
    ["⚡", "High voltage"],
  ] as const;

  export const QUICK_REPLIES = [
    "Copy, all clear here.",
    "On my way, ETA 15 min.",
    "Signal check, how do you copy?",
    "Battery low, heading back to base.",
  ] as const;

  let {
    id,
    mode,
    tab = $bindable<ComposerMoreTab>("emoji"),
    remainingBytes,
    mentions,
    mentionFilter = "",
    senders = [],
    selectedSourceId = "",
    unavailablePrevious = false,
    oninsertemoji,
    oninsertquick,
    oninsertmention,
    onselectradio,
    onclose,
  }: {
    id: string;
    mode: "more" | "radio";
    tab?: ComposerMoreTab;
    remainingBytes: number;
    mentions: readonly MentionCandidate[];
    mentionFilter?: string;
    senders?: readonly MessageSender[];
    selectedSourceId?: string;
    unavailablePrevious?: boolean;
    oninsertemoji: (emoji: string) => void;
    oninsertquick: (text: string) => void;
    oninsertmention: (name: string) => void;
    onselectradio: (sourceId: string, name: string) => void;
    onclose: () => void;
  } = $props();

  const MAX_VISIBLE_MENTIONS = 20;

  const tabs: readonly [ComposerMoreTab, string][] = [
    ["emoji", "Emoji"],
    ["quick", "Quick replies"],
    ["mention", "Mention"],
  ];

  const filteredMentions = $derived.by(() => {
    const query = mentionFilter.trim().toLowerCase();
    if (!query) return mentions;
    return mentions.filter((item) => item.name.toLowerCase().includes(query));
  });
  const visibleMentions = $derived(
    filteredMentions.slice(0, MAX_VISIBLE_MENTIONS),
  );
  const hiddenMentionCount = $derived(
    Math.max(0, filteredMentions.length - visibleMentions.length),
  );

  function radioDetail(item: MessageSender): string {
    if (!item.ready)
      return item.reason ? reasonLabel(item.reason) : "Cannot send now";
    return item.over_mqtt ? "Ready, radio and MQTT" : "Ready, radio only";
  }

  function onTabKeyDown(event: KeyboardEvent, index: number): void {
    let next = -1;
    if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft")
      next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tabs.length - 1;
    if (next < 0) return;
    event.preventDefault();
    const target = tabs[next];
    if (!target) return;
    tab = target[0];
    document.getElementById(`${id}-tab-${target[0]}`)?.focus();
  }

  function onPopoverKeyDown(event: KeyboardEvent): void {
    if (event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    onclose();
  }
</script>

<div
  {id}
  class="messages-popover"
  role="dialog"
  tabindex="-1"
  aria-label={mode === "more" ? "Insert into message" : "Choose sending radio"}
  onkeydown={onPopoverKeyDown}
>
  {#if mode === "more"}
    <div class="messages-popover-tabs" role="tablist" aria-label="Insert type">
      {#each tabs as [value, label], index (value)}
        <button
          id={`${id}-tab-${value}`}
          type="button"
          class="messages-pop-tab"
          role="tab"
          aria-selected={tab === value}
          tabindex={tab === value ? 0 : -1}
          onclick={() => (tab = value)}
          onkeydown={(event) => onTabKeyDown(event, index)}
        >
          {label}
        </button>
      {/each}
    </div>
    {#if tab === "emoji"}
      <div class="messages-emoji-grid" role="group" aria-label="Emoji">
        {#each COMPOSER_EMOJI as [emoji, label] (emoji)}
          <button
            type="button"
            class="messages-emoji-btn"
            aria-label={label}
            disabled={byteLength(emoji) > remainingBytes}
            onclick={() => oninsertemoji(emoji)}
          >
            {emoji}
          </button>
        {/each}
      </div>
    {:else if tab === "quick"}
      <ul class="messages-pick-list" aria-label="Quick replies">
        {#each QUICK_REPLIES as text (text)}
          <li>
            <button
              type="button"
              class="messages-pick-btn"
              onclick={() => oninsertquick(text)}
            >
              <span>{text}</span>
            </button>
          </li>
        {/each}
      </ul>
    {:else if visibleMentions.length}
      <ul class="messages-pick-list" aria-label="Mention a radio">
        {#each visibleMentions as item (item.id)}
          <li>
            <button
              type="button"
              class="messages-pick-btn"
              onclick={() => oninsertmention(item.name)}
            >
              <strong><bdi>{item.name}</bdi></strong>
              {#if item.detail}
                <span class="messages-pick-sub">{item.detail}</span>
              {/if}
            </button>
          </li>
        {/each}
      </ul>
      {#if hiddenMentionCount > 0}
        <p class="metadata messages-pick-more">
          Showing {visibleMentions.length} of {filteredMentions.length} radios. Type
          part of a name after @ to narrow the list.
        </p>
      {/if}
    {:else}
      <p class="metadata">No matching radios.</p>
    {/if}
  {:else}
    <div
      class="messages-pick-list"
      role="radiogroup"
      aria-label="Sending radios"
    >
      {#if unavailablePrevious}
        <button
          type="button"
          class="messages-pick-btn"
          role="radio"
          aria-checked="true"
          disabled
        >
          <strong>Previously used radio</strong>
          <span class="messages-pick-sub is-danger">Unavailable</span>
        </button>
      {/if}
      {#each senders as item (item.source_id)}
        <button
          type="button"
          class="messages-pick-btn"
          role="radio"
          aria-checked={item.source_id === selectedSourceId}
          onclick={() => onselectradio(item.source_id, item.name)}
        >
          <strong><bdi>{item.name}</bdi></strong>
          <span class={["messages-pick-sub", { "is-danger": !item.ready }]}>
            {radioDetail(item)}
          </span>
        </button>
      {/each}
    </div>
  {/if}
</div>
