<script lang="ts">
  import { tick } from "svelte";
  import { dateTime } from "../../shared/format";
  import type { Message, MessageReaction } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import Icon from "../../ui/Icon.svelte";
  import {
    CONFLICT_NOTE,
    deliveryDetail,
    deliveryLabel,
    nodeName,
    onEscape,
    receptionLine,
  } from "./labels";
  import MessageDrawer from "./MessageDrawer.svelte";
  import {
    groupReactions,
    hasOwnReaction,
    QUICK_REACTIONS,
    validateReactionInput,
  } from "./reactions";
  import type { MessageContext, ThreadStore } from "./thread-store-types";

  let {
    message,
    reactions,
    trayOpen = $bindable(false),
    context,
    store,
    onclosereact,
  }: {
    message: Message;
    reactions: readonly MessageReaction[];
    trayOpen?: boolean;
    context: MessageContext;
    store?: ThreadStore;
    onclosereact?: () => void;
  } = $props();

  const uid = $props.id();
  let customOpen = $state(false);
  let customRaw = $state("");
  let whoKey = $state<string | null>(null);
  let customInput = $state<HTMLInputElement>();
  let whoCloseBtn = $state<HTMLButtonElement>();

  const groups = $derived(groupReactions(reactions));
  const quickOptions = $derived(
    QUICK_REACTIONS.map(([emoji, label]) => ({
      emoji,
      label,
      mine: hasOwnReaction(reactions, emoji),
    })),
  );
  const whoGroup = $derived(
    whoKey ? (groups.find((item) => item.key === whoKey) ?? null) : null,
  );
  const customCheck = $derived(validateReactionInput(customRaw));

  $effect(() => {
    if (!trayOpen) {
      customOpen = false;
      customRaw = "";
    }
  });

  function receptionSummary(item: MessageReaction): string {
    const parts: string[] = [];
    if (item.delivery) {
      parts.push(deliveryLabel(item.delivery));
      const detail = deliveryDetail(item.delivery);
      if (detail) parts.push(detail);
    }
    const first = item.receptions[0];
    if (first) {
      const signal = receptionLine(first);
      if (signal) parts.push(signal);
    }
    if (!parts.length) parts.push(dateTime(item.at));
    return parts.join(" · ");
  }

  async function sendEmoji(emoji: string): Promise<void> {
    if (hasOwnReaction(reactions, emoji)) {
      whoKey = `text:${emoji}`;
      trayOpen = false;
      store?.setStatus(`You already sent ${emoji}.`);
      await tick();
      whoCloseBtn?.focus();
      return;
    }
    const sent = await context.onreact?.(message, emoji);
    if (sent !== false) {
      trayOpen = false;
      customOpen = false;
      customRaw = "";
    }
  }

  async function submitCustom(): Promise<void> {
    if (!customCheck.valid) return;
    await sendEmoji(customCheck.text);
  }

  function closeTray(): void {
    trayOpen = false;
    onclosereact?.();
  }

  function closeWho(): void {
    const key = whoKey;
    whoKey = null;
    if (!key) return;
    void tick().then(() => {
      document
        .querySelector<HTMLElement>(
          `[data-rx-pill="${CSS.escape(`${message.id}:${key}`)}"]`,
        )
        ?.focus();
    });
  }
</script>

{#if groups.length}
  <div class="message-rx-bar" role="group" aria-label="Reactions">
    {#each groups as group (group.key)}
      <button
        type="button"
        class={[
          "message-rx-pill",
          { "is-mine": group.mine, "is-failed": group.failed },
        ]}
        data-rx-pill={`${message.id}:${group.key}`}
        aria-expanded={whoKey === group.key}
        aria-label={group.failed
          ? `${group.label}, not sent${group.items.length > 1 ? `, ${group.items.length} attempts` : ""}`
          : `${group.label}, ${group.items.length} ${group.items.length === 1 ? "reaction" : "reactions"}${group.mine ? ", includes yours" : ""}`}
        onclick={() => {
          whoKey = whoKey === group.key ? null : group.key;
        }}
      >
        <span>{group.label}</span>
        {#if group.failed}
          <span class="message-rx-failed-label">Not sent</span>
        {:else}
          <span>{group.items.length}</span>
          {#if group.mine}
            <span class="message-rx-self-dot" aria-hidden="true"></span>
          {/if}
        {/if}
      </button>
    {/each}
  </div>
{/if}

{#if trayOpen}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes reaction tray) -->
  <div
    class="message-rx-tray"
    role="region"
    aria-label="Choose a reaction"
    onkeydown={onEscape(closeTray)}
  >
    <div class="message-rx-strip" role="group" aria-label="Quick reactions">
      {#each quickOptions as option (option.emoji)}
        <button
          type="button"
          class="message-quick-rx-btn"
          aria-pressed={option.mine}
          aria-label={option.mine
            ? `Already sent ${option.label}`
            : `Send reaction: ${option.label}`}
          data-tip={option.label}
          disabled={store?.isReacting(message.id, option.emoji) ?? false}
          aria-busy={store?.isReacting(message.id, option.emoji) || undefined}
          onclick={() => void sendEmoji(option.emoji)}
        >
          <span>{option.emoji}</span>
          {#if option.mine}
            <span
              class="message-rx-self-dot message-quick-rx-dot"
              aria-hidden="true"
            ></span>
          {/if}
        </button>
      {/each}
      <button
        type="button"
        class="message-quick-rx-btn message-quick-rx-more"
        aria-label="Any emoji"
        aria-expanded={customOpen}
        data-tip="Any emoji"
        onclick={() => {
          customOpen = !customOpen;
          if (customOpen) void tick().then(() => customInput?.focus());
        }}
      >
        <Icon name="plus" />
      </button>
    </div>

    <p class="message-airtime-line">
      Sent by radio{context.overMqtt ? " and over MQTT" : ""}{context.radioName
        ? ` from ${context.radioName}`
        : ""}
    </p>

    {#if customOpen}
      <div class="message-custom-rx-wrap">
        <label for={`${uid}-custom`} class="sr-only">
          Any emoji or short reaction
        </label>
        <div class="message-custom-rx-row">
          <input
            bind:this={customInput}
            id={`${uid}-custom`}
            type="text"
            class="message-custom-rx-input"
            aria-invalid={customCheck.tooLong ? "true" : undefined}
            aria-describedby={`${uid}-custom-err`}
            value={customRaw}
            oninput={(event) => {
              const cleaned = event.currentTarget.value.replace(/\r?\n/g, "");
              if (cleaned !== event.currentTarget.value)
                event.currentTarget.value = cleaned;
              customRaw = cleaned;
            }}
            onkeydown={(event) => {
              if (
                event.key === "Enter" &&
                !event.isComposing &&
                customCheck.valid
              ) {
                event.preventDefault();
                void submitCustom();
              }
            }}
          />
          <Button
            variant="secondary"
            pending={customCheck.valid &&
              (store?.isReacting(message.id, customCheck.text) ?? false)}
            disabled={!customCheck.valid}
            onclick={() => void submitCustom()}
          >
            React
          </Button>
        </div>
        <p
          id={`${uid}-custom-err`}
          class="message-custom-rx-error"
          role="alert"
        >
          {customCheck.tooLong ? "Too long for a reaction" : ""}
        </p>
      </div>
    {/if}
  </div>
{/if}

{#if whoGroup}
  <MessageDrawer
    label={`${whoGroup.label} ${whoGroup.failed ? "Not sent" : "Who reacted"}`}
    title={`${whoGroup.label} ${whoGroup.failed ? "Not sent" : "Who reacted"} (${whoGroup.items.length})`}
    closeLabel="Close who reacted"
    bind:closeBtn={whoCloseBtn}
    onclose={closeWho}
  >
    <ul class="message-who-list">
      {#each whoGroup.items as item (item.id)}
        <li class="message-who-row">
          <div class="message-who-info">
            <p class="message-who-sender">
              <bdi>{nodeName(item.sender)}</bdi>{item.outgoing ? " (you)" : ""}
            </p>
            <p class="metadata">{receptionSummary(item)}</p>
            {#if item.conflicting}
              <p class="message-warning">{CONFLICT_NOTE}</p>
            {/if}
          </div>
          <div class="message-who-actions">
            {#if context.canCancel && item.delivery?.state === "waiting"}
              <Button
                variant="quiet"
                pending={store?.isCanceling(item.delivery.command_id) ?? false}
                onclick={() =>
                  item.delivery &&
                  void context.oncancel?.(item.delivery.command_id)}
              >
                Cancel
              </Button>
            {/if}
            {#if context.canDelete && item.text !== null}
              <Button variant="quiet" onclick={() => context.ondelete?.(item)}>
                Delete reaction
              </Button>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  </MessageDrawer>
{/if}
