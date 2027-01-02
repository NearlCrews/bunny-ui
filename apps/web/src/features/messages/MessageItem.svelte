<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { clockTime } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { hasInlineDelivery } from "./delivery-trace";
  import {
    CONFLICT_NOTE,
    deliveryLabel,
    moveIndex,
    nodeMark,
    nodeName,
    nodeTone,
    receivedSignal,
    RELAYED,
    textLabel,
  } from "./labels";
  import MessageChainChip from "./MessageChainChip.svelte";
  import MessageDelivery from "./MessageDelivery.svelte";
  import MessageDetails from "./MessageDetails.svelte";
  import MessageIcon, { type MessageIconName } from "./MessageIcon.svelte";
  import MessageQuote from "./MessageQuote.svelte";
  import MessageReactions from "./MessageReactions.svelte";
  import MessageText from "./MessageText.svelte";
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

  type Panel = "react" | "details";
  let selected = $state(false);
  let panel = $state<Panel | null>(null);
  let copied = $state(false);
  let toolbarEl: HTMLDivElement | undefined;
  let copyTimer: ReturnType<typeof setTimeout> | undefined;

  onDestroy(() => clearTimeout(copyTimer));

  const name = $derived(nodeName(message.sender));
  const delivery = $derived(message.delivery);
  const reactionError = $derived(store?.reactionError(message.id));
  const signal = $derived(
    message.outgoing ? null : receivedSignal(message.receptions),
  );
  const status = $derived(delivery ? deliveryLabel(delivery) : signal?.text);
  // Others know a message only by its packet, which one that never left does not have.
  const answerable = $derived(
    context.canAct &&
      (!delivery ||
        ["dispatched", "sent", "delivered", "no_confirmation"].includes(
          delivery.state,
        )),
  );
  const expanded = $derived(selected || panel !== null);

  function toggle(kind: Panel): void {
    panel = panel === kind ? null : kind;
  }

  function toggleSelected(): void {
    selected = !selected;
    if (!selected) panel = null;
  }

  function onBubbleClick({
    currentTarget,
    target,
  }: MouseEvent & { currentTarget: HTMLElement }): void {
    if (target instanceof Element && target.closest("button, a")) return;
    const selection = getSelection();
    // Who selects text wants to copy a part of it.
    if (
      selection?.toString().trim() &&
      selection.containsNode(currentTarget, true)
    )
      return;
    toggleSelected();
  }

  function onToolbarKeyDown(event: KeyboardEvent): void {
    if (event.key === "Escape" && panel) {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    const buttons = [
      ...(toolbarEl?.querySelectorAll<HTMLButtonElement>(
        "button:not(:disabled)",
      ) ?? []),
    ];
    const next = moveIndex(
      event.key,
      buttons.indexOf(document.activeElement as HTMLButtonElement),
      buttons.length,
      true,
    );
    if (next < 0) return;
    event.preventDefault();
    buttons[next]?.focus();
  }

  /** Close what a tool opened, and go back to that tool. */
  function close(): void {
    const kind = panel;
    panel = null;
    void tick().then(() =>
      toolbarEl
        ?.querySelector<HTMLButtonElement>(`[data-tool="${kind}"]`)
        ?.focus(),
    );
  }

  async function copyMessage(): Promise<void> {
    try {
      // Without a secure connection there is no clipboard, which ends here as well.
      await navigator.clipboard.writeText(message.text ?? "");
      copied = true;
      store?.setStatus("Message copied.");
      clearTimeout(copyTimer);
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
</script>

{#snippet tool(
  kind: string,
  label: string,
  icon: MessageIconName,
  onclick: () => void,
  first = false,
  disabled = false,
)}
  <button
    type="button"
    class={["message-act-btn", { "is-chosen": icon === "check" }]}
    data-tool={kind}
    aria-label={label}
    data-tip={label}
    tabindex={first ? 0 : -1}
    aria-expanded={kind === "react" || kind === "details"
      ? panel === kind
      : undefined}
    {disabled}
    {onclick}
  >
    <MessageIcon name={icon} size="small" />
    <span class="message-act-label">{label}</span>
  </button>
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
      "message-to-you": message.to_you,
      "message-highlighted": highlighted,
      "is-selected": expanded,
    },
  ]}
>
  {#if !message.outgoing && !grouped}
    <span
      class="message-mark"
      data-tone={nodeTone(message.sender)}
      aria-hidden="true"
    >
      {nodeMark(message.sender)}
    </span>
  {/if}
  <div class="message-header">
    <p class={["message-sender", { "sr-only": message.outgoing || grouped }]}>
      <bdi>{name}</bdi>
    </p>
    {#if message.to_you}<span class="sr-only">To you</span>{/if}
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
  </div>

  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions (keyboard users use the toolbar and Actions button) -->
  <div class="message-bubble" onclick={onBubbleClick}>
    <MessageQuote
      {message}
      {answered}
      onjump={store ? (id) => void store.jumpTo(id) : undefined}
    />
    {#if message.text === null}
      <p class="metadata">{textLabel(message)}</p>
    {:else}
      <p class="message-text" dir="auto">
        <MessageText text={message.text} terms={highlightTerms} />
      </p>
    {/if}
  </div>

  <MessageReactions
    {message}
    trayOpen={panel === "react"}
    {context}
    {store}
    onclosetray={close}
  >
    <div class="message-meta">
      <div class="message-info">
        {#if signal && signal.strength !== "unknown"}
          <span
            class="message-bars"
            data-strength={signal.strength}
            aria-hidden="true"
          ></span>
        {/if}
        <span class="message-time">
          {#if status}{status}{#if signal?.relayed}<span class="sr-only">
                &nbsp;{RELAYED}
              </span>{/if}&nbsp;·{/if}
          <time datetime={message.at}>{clockTime(message.at)}</time>
        </span>
        <MessageChainChip {message} {store} />
      </div>
      <button
        type="button"
        class="message-more-trigger"
        aria-expanded={expanded}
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
      {#if answerable}
        {@render tool("react", "React", "smile", () => toggle("react"), true)}
        {@render tool(
          "reply",
          "Reply",
          "reply",
          () => context.onreply?.(message),
          false,
          context.sending,
        )}
      {/if}
      {#if message.text !== null}
        {@render tool(
          "copy",
          copied ? "Copied" : "Copy",
          copied ? "check" : "copy",
          () => void copyMessage(),
          !answerable,
        )}
      {/if}
      {@render tool(
        "details",
        "Details",
        "info",
        () => toggle("details"),
        !answerable && message.text === null,
      )}
    </div>
  </MessageReactions>

  {#if panel === "details"}
    <MessageDetails
      {message}
      canDelete={context.canDelete}
      ondelete={(target) => context.ondelete?.(target)}
      onclose={close}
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
