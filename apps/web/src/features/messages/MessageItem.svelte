<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { clockTime } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { deliveryLabel, nodeName, textLabel } from "./labels";
  import MessageChainChip from "./MessageChainChip.svelte";
  import MessageDelivery from "./MessageDelivery.svelte";
  import MessageDetails from "./MessageDetails.svelte";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageQuote from "./MessageQuote.svelte";
  import MessageReactions from "./MessageReactions.svelte";
  import type { ThreadStore } from "./thread-store-types";

  let {
    message,
    answered,
    tapbacks,
    grouped = false,
    highlighted = false,
    selectedMatch = false,
    now: _now = new Date(),
    canAct,
    canCancel,
    canDelete,
    sending = false,
    radioName = "",
    overMqtt = false,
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
    onannounce,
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
    onannounce?: (text: string) => void;
  } = $props();

  let selected = $state(false);
  let trayOpen = $state(false);
  let detailsOpen = $state(false);
  let copied = $state(false);
  let activeToolIndex = $state(0);
  let bubbleEl = $state<HTMLDivElement>();
  let toolbarEl = $state<HTMLDivElement>();
  let reactBtn = $state<HTMLButtonElement>();
  let detailsBtn = $state<HTMLButtonElement>();
  let copyTimer: ReturnType<typeof setTimeout> | undefined;

  onDestroy(() => {
    if (copyTimer !== undefined) clearTimeout(copyTimer);
  });

  const name = $derived(nodeName(message.sender));
  const delivery = $derived(message.delivery);
  const timeText = $derived(clockTime(message.at));
  const metaLine = $derived(
    delivery ? `${deliveryLabel(delivery)} · ${timeText}` : timeText,
  );
  // Others know a message only by its packet, which one that never left does not have.
  const answerable = $derived(
    canAct &&
      (!delivery ||
        ["sent", "delivered", "no_confirmation"].includes(delivery.state)),
  );
  const hasCopy = $derived(message.text !== null);
  const toolKinds = $derived.by(() => {
    const list: Array<"react" | "reply" | "copy" | "details"> = [];
    if (answerable) list.push("react", "reply");
    if (hasCopy) list.push("copy");
    list.push("details");
    return list;
  });
  const clampedToolIndex = $derived(
    Math.min(activeToolIndex, Math.max(0, toolKinds.length - 1)),
  );
  const isExpanded = $derived(selected || trayOpen || detailsOpen);
  const hasTags = $derived(
    Boolean(message.verified || message.decoding || selectedMatch),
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

  function toggleSelected(): void {
    if (selected) {
      selected = false;
      trayOpen = false;
      detailsOpen = false;
    } else {
      selected = true;
    }
  }

  function onBubbleClick(event: MouseEvent): void {
    const target = event.target;
    if (target instanceof Element && target.closest("button, a")) return;
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed && selection.toString().trim()) {
      const anchor = selection.anchorNode;
      const focus = selection.focusNode;
      if (
        (anchor && bubbleEl?.contains(anchor)) ||
        (focus && bubbleEl?.contains(focus))
      ) {
        return;
      }
    }
    toggleSelected();
  }

  function onToolbarKeyDown(event: KeyboardEvent): void {
    if (!toolbarEl) return;
    const buttons = [
      ...toolbarEl.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"),
    ];
    if (!buttons.length) return;
    const current = buttons.indexOf(
      document.activeElement as HTMLButtonElement,
    );
    let next = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      next = current >= 0 ? (current + 1) % buttons.length : 0;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      next =
        current >= 0
          ? (current - 1 + buttons.length) % buttons.length
          : buttons.length - 1;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = buttons.length - 1;
    }
    if (next < 0) return;
    event.preventDefault();
    const targetBtn = buttons[next];
    if (!targetBtn) return;
    const kindIndex = Number(targetBtn.dataset.toolIndex ?? "0");
    activeToolIndex = kindIndex;
    targetBtn.focus();
  }

  async function copyMessage(): Promise<void> {
    if (message.text === null) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error("unavailable");
      await navigator.clipboard.writeText(message.text);
      copied = true;
      onannounce?.("Message copied.");
      if (copyTimer !== undefined) clearTimeout(copyTimer);
      copyTimer = setTimeout(() => {
        copied = false;
      }, 1800);
    } catch {
      onannounce?.("Message not copied. Select it instead.");
    }
  }

  function closeDetails(): void {
    detailsOpen = false;
    void tick().then(() => detailsBtn?.focus());
  }
</script>

{#snippet conflict()}
  <p class="message-warning">
    Another packet had the same sender and number, but different text. This is
    the first one that arrived.
  </p>
{/snippet}

{#snippet messageTags()}
  {#if message.verified}
    <span class="message-tag">
      <MessageIcon name="shield" size="small" />
      Verified <span class="sr-only">sender</span>
    </span>
  {/if}
  {#if message.decoding}
    <span class="message-tag">Decoded later</span>
  {/if}
  {#if selectedMatch}
    <span class="message-tag message-tag-selected">Selected match</span>
  {/if}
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
      "is-selected": isExpanded,
    },
  ]}
>
  {#if message.outgoing || grouped}
    <p class="sr-only"><bdi>{name}</bdi></p>
    {#if hasTags}
      <div class="message-header">
        {@render messageTags()}
      </div>
    {/if}
  {:else}
    <div class="message-header">
      <p class="message-sender"><bdi>{name}</bdi></p>
      {@render messageTags()}
    </div>
  {/if}

  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions (keyboard users use the toolbar and Actions button) -->
  <div bind:this={bubbleEl} class="message-bubble" onclick={onBubbleClick}>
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

  <div class="message-foot">
    <div class="message-meta">
      <time class="message-time" datetime={message.at}>{metaLine}</time>
      <button
        type="button"
        class="message-more-trigger"
        aria-expanded={isExpanded}
        aria-label={`Actions for message from ${name}`}
        onclick={toggleSelected}
      >
        …
      </button>
    </div>

    <div
      bind:this={toolbarEl}
      class="message-actions"
      role="toolbar"
      tabindex="-1"
      aria-label={`Actions for message from ${name}`}
      onkeydown={onToolbarKeyDown}
    >
      {#each toolKinds as kind, index (kind)}
        {#if kind === "react"}
          <button
            bind:this={reactBtn}
            type="button"
            class="message-act-btn"
            data-tool-index={index}
            aria-label="React"
            data-tip="React"
            tabindex={clampedToolIndex === index ? 0 : -1}
            aria-expanded={trayOpen}
            onfocus={() => (activeToolIndex = index)}
            onclick={() => {
              trayOpen = !trayOpen;
              if (trayOpen) detailsOpen = false;
            }}
          >
            <MessageIcon name="smile" size="small" />
            <span class="message-act-label">React</span>
          </button>
        {:else if kind === "reply"}
          <button
            type="button"
            class="message-act-btn"
            data-tool-index={index}
            aria-label="Reply"
            data-tip="Reply"
            tabindex={clampedToolIndex === index ? 0 : -1}
            disabled={sending}
            onfocus={() => (activeToolIndex = index)}
            onclick={onreply}
          >
            <MessageIcon name="reply" size="small" />
            <span class="message-act-label">Reply</span>
          </button>
        {:else if kind === "copy"}
          <button
            type="button"
            class={["message-act-btn", { "is-active": copied }]}
            data-tool-index={index}
            aria-label={copied ? "Copied" : "Copy"}
            data-tip={copied ? "Copied" : "Copy"}
            tabindex={clampedToolIndex === index ? 0 : -1}
            onfocus={() => (activeToolIndex = index)}
            onclick={() => void copyMessage()}
          >
            <MessageIcon name={copied ? "check" : "copy"} size="small" />
            <span class="message-act-label">{copied ? "Copied" : "Copy"}</span>
          </button>
        {:else}
          <button
            bind:this={detailsBtn}
            type="button"
            class="message-act-btn"
            data-tool-index={index}
            aria-label="Details"
            data-tip="Details"
            tabindex={clampedToolIndex === index ? 0 : -1}
            aria-expanded={detailsOpen}
            onfocus={() => (activeToolIndex = index)}
            onclick={() => {
              detailsOpen = !detailsOpen;
              if (detailsOpen) trayOpen = false;
            }}
          >
            <MessageIcon name="info" size="small" />
            <span class="message-act-label">Details</span>
          </button>
        {/if}
      {/each}
    </div>
  </div>

  <MessageReactions
    messageId={message.id}
    reactions={tapbacks}
    bind:trayOpen
    {radioName}
    {overMqtt}
    {canCancel}
    {canDelete}
    {isReacting}
    {isCanceling}
    {onreact}
    {oncancel}
    {ondelete}
    {onannounce}
    onclosereact={() => void tick().then(() => reactBtn?.focus())}
  />

  <MessageChainChip {message} {store} />

  {#if detailsOpen}
    <MessageDetails {message} {canDelete} {ondelete} onclose={closeDetails} />
  {/if}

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
