<script lang="ts">
  import { shortTime, timeZoneName } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import { deliveryDetail, deliveryLabel, nodeName, textLabel } from "./labels";
  import MessageChainChip from "./MessageChainChip.svelte";
  import MessageDelivery from "./MessageDelivery.svelte";
  import MessageDetails from "./MessageDetails.svelte";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageQuote from "./MessageQuote.svelte";
  import type { ThreadStore } from "./thread-store-types";

  let {
    message,
    answered,
    tapbacks,
    grouped = false,
    highlighted = false,
    selectedMatch = false,
    now = new Date(),
    canAct,
    canCancel,
    canDelete,
    sending = false,
    radioName: _radioName = "",
    overMqtt: _overMqtt = false,
    highlightTerms = [],
    store,
    isReacting = () => false,
    isCanceling = () => false,
    reactionError = "",
    onreply,
    onreact,
    oncancel,
    ondelete,
    onjump,
  }: {
    message: Message;
    /** The message that this one answers, when it is loaded. */
    answered: Message | undefined;
    tapbacks: readonly Message[];
    grouped?: boolean;
    highlighted?: boolean;
    selectedMatch?: boolean;
    now?: Date;
    /** Whether a radio can send an answer now. */
    canAct: boolean;
    canCancel: boolean;
    canDelete: boolean;
    sending?: boolean;
    radioName?: string;
    overMqtt?: boolean;
    highlightTerms?: readonly string[];
    store?: ThreadStore;
    isReacting?: (emoji?: string) => boolean;
    isCanceling?: (commandId: string) => boolean;
    reactionError?: string;
    onreply: () => void;
    onreact: (emoji: string) => Promise<boolean> | void;
    oncancel: (commandId: string) => Promise<boolean> | void;
    ondelete: (target: Message) => void;
    onjump?: (messageId: string) => void;
  } = $props();

  const EMOJI = [
    ["👍", "Thumbs up"],
    ["👎", "Thumbs down"],
    ["❤️", "Heart"],
    ["😂", "Laughter"],
    ["‼️", "Exclamation"],
    ["❓", "Question"],
  ] as const;

  const name = $derived(nodeName(message.sender));
  const delivery = $derived(message.delivery);
  const time = $derived(
    `${delivery ? `${deliveryLabel(delivery)}, ` : ""}${shortTime(message.at, now, true)} ${timeZoneName(message.at)}`,
  );
  // Others know a message only by its packet, which one that never left does not have.
  const answerable = $derived(
    canAct &&
      (!delivery ||
        ["sent", "delivered", "no_confirmation"].includes(delivery.state)),
  );

  const textParts = $derived.by(() => {
    const text = message.text;
    if (text === null) return [];
    const terms = highlightTerms
      .map((term) => term.trim())
      .filter(Boolean)
      .sort((a, b) => b.length - a.length);
    if (!terms.length) return [{ text, hit: false }];
    const escaped = terms.map((term) =>
      term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
    );
    const pattern = new RegExp(`(${escaped.join("|")})`, "gi");
    const parts: Array<{ text: string; hit: boolean }> = [];
    let last = 0;
    for (const match of text.matchAll(pattern)) {
      const start = match.index ?? 0;
      if (start > last)
        parts.push({ text: text.slice(last, start), hit: false });
      parts.push({ text: match[0], hit: true });
      last = start + match[0].length;
    }
    if (last < text.length) parts.push({ text: text.slice(last), hit: false });
    return parts.length ? parts : [{ text, hit: false }];
  });
</script>

{#snippet conflict()}
  <p class="message-warning">
    Another packet had the same sender and number, but different text. This is
    the first one that arrived.
  </p>
{/snippet}

<li
  id={`msg-${message.id}`}
  tabindex="-1"
  class={[
    "message",
    {
      "message-own": message.outgoing,
      "message-grouped": grouped,
      "message-highlighted": highlighted,
    },
  ]}
>
  {#if message.outgoing}
    <p class="sr-only"><bdi>{name}</bdi></p>
  {:else if grouped}
    <p class="sr-only"><bdi>{name}</bdi></p>
    {#if message.verified || message.decoding || selectedMatch}
      <div class="message-header">
        {#if message.verified}
          <span class="message-tag">
            <MessageIcon name="shield" size="small" />
            Verified
          </span>
        {/if}
        {#if message.decoding}
          <span class="message-tag">Decoded later</span>
        {/if}
        {#if selectedMatch}
          <span class="message-tag message-tag-selected">Selected match</span>
        {/if}
      </div>
    {/if}
  {:else}
    <div class="message-header">
      <p class="message-sender"><bdi>{name}</bdi></p>
      {#if message.verified}
        <span class="message-tag">
          <MessageIcon name="shield" size="small" />
          Verified
        </span>
      {/if}
      {#if message.decoding}
        <span class="message-tag">Decoded later</span>
      {/if}
      {#if selectedMatch}
        <span class="message-tag message-tag-selected">Selected match</span>
      {/if}
    </div>
  {/if}
  <div class="message-bubble">
    <MessageQuote {message} {answered} {onjump} />
    {#if message.text === null}
      <p class="metadata">{textLabel(message)}</p>
    {:else}
      <p class="message-text" dir="auto">
        {#each textParts as part, index (index)}{#if part.hit}<mark
              class="messages-hit"
            >
              {part.text}
            </mark>{:else}{part.text}{/if}{/each}
      </p>
    {/if}
  </div>
  {#if tapbacks.length}
    <ul class="message-tapbacks" aria-label="Reactions">
      {#each tapbacks as tapback (tapback.id)}<li>
          {tapback.text ?? "Reaction"}
          <bdi>{nodeName(tapback.sender)}</bdi>{[
            "",
            tapback.text === null ? textLabel(tapback) : "",
            tapback.delivery && tapback.delivery.state !== "sent"
              ? deliveryLabel(tapback.delivery)
              : "",
            tapback.delivery ? deliveryDetail(tapback.delivery) : "",
          ]
            .filter((part, index) => !index || part)
            .join(", ")}
          {#if tapback.conflicting}{@render conflict()}{/if}
          {#if canCancel && tapback.delivery?.state === "waiting"}
            <Button
              variant="quiet"
              pending={isCanceling(tapback.delivery.command_id)}
              onclick={() =>
                tapback.delivery && void oncancel(tapback.delivery.command_id)}
            >
              Cancel reaction
            </Button>
          {/if}
        </li>{/each}
    </ul>
  {/if}
  <MessageChainChip {message} {store} />
  <details class="message-details">
    <!-- The spoken name starts with the visible text, so that voice control finds it. -->
    <summary aria-label={`${time}. Details of the message from ${name}`}>
      {time}
    </summary>
    {#if answerable}
      <div class="message-emoji" role="group" aria-label="Answer">
        <Button
          variant="quiet"
          aria-label={`Reply to ${name}`}
          disabled={sending}
          onclick={onreply}
        >
          Reply
        </Button>
        {#each EMOJI as [emoji, label] (emoji)}<Button
            variant="quiet"
            pending={isReacting(emoji)}
            aria-label={`Send reaction: ${label}`}
            data-tip={label}
            onclick={() => void onreact(emoji)}
          >
            {emoji}
          </Button>{/each}
      </div>
    {/if}
    <MessageDetails {message} {tapbacks} {canDelete} {ondelete} />
  </details>
  {#if reactionError}
    <p class="field-error message-reaction-error" role="alert">
      {reactionError}
    </p>
  {/if}
  {#if message.conflicting}{@render conflict()}{/if}
  <MessageDelivery
    {message}
    {canCancel}
    canceling={delivery ? isCanceling(delivery.command_id) : false}
    oncancel={(commandId) => void oncancel(commandId)}
  />
</li>
