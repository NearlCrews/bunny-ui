<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { clockTime } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { hasInlineDelivery } from "./delivery-trace";
  import {
    CONFLICT_NOTE,
    deliveryLabel,
    moveIndex,
    nodeName,
    textLabel,
  } from "./labels";
  import MessageChainChip from "./MessageChainChip.svelte";
  import MessageDelivery from "./MessageDelivery.svelte";
  import MessageDetails from "./MessageDetails.svelte";
  import MessageIcon, { type MessageIconName } from "./MessageIcon.svelte";
  import MessageQuote from "./MessageQuote.svelte";
  import MessageReactions from "./MessageReactions.svelte";
  import type { MessageContext, ThreadStore } from "./thread-store-types";

  let {
    message,
    answered,
    grouped = false,
    highlighted = false,
    selectedMatch = false,
    context,
    highlightTerms = [],
    store,
  }: {
    message: Message;
    /** The message that this one answers, when it is loaded. */
    answered: Message | undefined;
    grouped?: boolean;
    highlighted?: boolean;
    selectedMatch?: boolean;
    context: MessageContext;
    highlightTerms?: readonly string[];
    store?: ThreadStore;
  } = $props();

  let selected = $state(false);
  let trayOpen = $state(false);
  let detailsOpen = $state(false);
  let copied = $state(false);
  let activeToolIndex = $state(0);
  let bubbleEl = $state<HTMLDivElement>();
  let toolbarEl = $state<HTMLDivElement>();
  let copyTimer: ReturnType<typeof setTimeout> | undefined;

  onDestroy(() => {
    if (copyTimer !== undefined) clearTimeout(copyTimer);
  });

  const name = $derived(nodeName(message.sender));
  const delivery = $derived(message.delivery);
  const reactionError = $derived(store?.reactionError(message.id) ?? "");
  const timeText = $derived(clockTime(message.at));
  const metaLine = $derived(
    delivery ? `${deliveryLabel(delivery)} · ${timeText}` : timeText,
  );
  // Others know a message only by its packet, which one that never left does not have.
  const answerable = $derived(
    context.canAct &&
      (!delivery ||
        ["dispatched", "sent", "delivered", "no_confirmation"].includes(
          delivery.state,
        )),
  );
  interface ToolItem {
    kind: "react" | "reply" | "copy" | "details";
    label: string;
    icon: MessageIconName;
    active?: boolean;
    expanded?: boolean;
    disabled?: boolean;
    onclick: () => void;
  }
  const tools = $derived.by<ToolItem[]>(() => {
    const list: ToolItem[] = [];
    if (answerable) {
      list.push(
        {
          kind: "react",
          label: "React",
          icon: "smile",
          expanded: trayOpen,
          onclick: () => {
            trayOpen = !trayOpen;
            if (trayOpen) detailsOpen = false;
          },
        },
        {
          kind: "reply",
          label: "Reply",
          icon: "reply",
          disabled: context.sending,
          onclick: () => context.onreply?.(message),
        },
      );
    }
    if (message.text !== null) {
      list.push({
        kind: "copy",
        label: copied ? "Copied" : "Copy",
        icon: copied ? "check" : "copy",
        active: copied,
        onclick: () => void copyMessage(),
      });
    }
    list.push({
      kind: "details",
      label: "Details",
      icon: "info",
      expanded: detailsOpen,
      onclick: () => {
        detailsOpen = !detailsOpen;
        if (detailsOpen) trayOpen = false;
      },
    });
    return list;
  });
  const clampedToolIndex = $derived(
    Math.min(activeToolIndex, Math.max(0, tools.length - 1)),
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
    if (event.key === "Escape" && detailsOpen) {
      event.preventDefault();
      event.stopPropagation();
      closeDetails();
      return;
    }
    if (!toolbarEl) return;
    const buttons = [
      ...toolbarEl.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"),
    ];
    const current = buttons.indexOf(
      document.activeElement as HTMLButtonElement,
    );
    const next = moveIndex(event.key, current, buttons.length, true);
    if (next < 0) return;
    event.preventDefault();
    const targetBtn = buttons[next];
    if (!targetBtn) return;
    activeToolIndex = Number(targetBtn.dataset.toolIndex ?? "0");
    targetBtn.focus();
  }

  function focusTool(kind: ToolItem["kind"]): void {
    void tick().then(() => {
      toolbarEl
        ?.querySelector<HTMLButtonElement>(`[data-tool="${kind}"]`)
        ?.focus();
    });
  }

  async function copyMessage(): Promise<void> {
    if (message.text === null) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error("unavailable");
      await navigator.clipboard.writeText(message.text);
      copied = true;
      store?.setStatus("Message copied.");
      if (copyTimer !== undefined) clearTimeout(copyTimer);
      copyTimer = setTimeout(() => {
        copied = false;
      }, 1800);
    } catch {
      store?.setStatus("Message not copied. Select it instead.");
    }
  }

  /** What a press opens under the newest message would otherwise be below the visible part. */
  async function revealGrowth(row: HTMLElement): Promise<void> {
    const height = row.offsetHeight;
    await tick();
    if (row.offsetHeight > height) row.scrollIntoView({ block: "nearest" });
  }

  function closeDetails(): void {
    detailsOpen = false;
    focusTool("details");
  }
</script>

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

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions (only follows what the controls inside do) -->
<li
  id={`msg-${message.id}`}
  tabindex="-1"
  onclick={(event) => void revealGrowth(event.currentTarget)}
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
    <MessageQuote
      {message}
      {answered}
      onjump={store ? (id) => void store.jumpTo(id) : undefined}
    />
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
      {#each tools as tool, index (tool.kind)}
        <button
          type="button"
          class={["message-act-btn", { "is-chosen": tool.active }]}
          data-tool={tool.kind}
          data-tool-index={index}
          aria-label={tool.label}
          data-tip={tool.label}
          tabindex={clampedToolIndex === index ? 0 : -1}
          aria-expanded={tool.expanded}
          disabled={tool.disabled}
          onfocus={() => (activeToolIndex = index)}
          onclick={tool.onclick}
        >
          <MessageIcon name={tool.icon} size="small" />
          <span class="message-act-label">{tool.label}</span>
        </button>
      {/each}
    </div>
  </div>

  <MessageReactions
    {message}
    reactions={message.reactions}
    bind:trayOpen
    {context}
    {store}
    onclosereact={() => focusTool("react")}
  />

  <MessageChainChip {message} {store} />

  {#if detailsOpen}
    <MessageDetails
      {message}
      canDelete={context.canDelete}
      ondelete={(target) => context.ondelete?.(target)}
      onclose={closeDetails}
    />
  {/if}

  {#if reactionError}
    <p class="field-error message-reaction-error" role="alert">
      {reactionError}
    </p>
  {/if}
  {#if message.conflicting}
    <p class="message-warning">{CONFLICT_NOTE}</p>
  {/if}
  {#if delivery && hasInlineDelivery(delivery.state)}
    <MessageDelivery
      {message}
      canceling={store?.isCanceling(delivery.command_id) ?? false}
      oncancel={(commandId) => void context.oncancel?.(commandId)}
    />
  {/if}
</li>
