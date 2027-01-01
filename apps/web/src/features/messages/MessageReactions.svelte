<script lang="ts">
  import { tick } from "svelte";
  import { dateTime, pluralize } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { ingestClassLabel } from "../../shared/record-labels";
  import Button from "../../ui/Button.svelte";
  import Icon from "../../ui/Icon.svelte";
  import { deliveryDetail, deliveryLabel, nodeName } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import {
    groupReactions,
    hasOwnReaction,
    QUICK_REACTIONS,
    validateReactionInput,
  } from "./reactions";

  let {
    messageId,
    reactions,
    trayOpen = $bindable(false),
    radioName = "",
    overMqtt = false,
    canCancel,
    canDelete,
    isReacting = () => false,
    isCanceling = () => false,
    onreact,
    oncancel,
    ondelete,
    onannounce,
    onclosereact,
  }: {
    messageId: string;
    reactions: readonly Message[];
    trayOpen?: boolean;
    radioName?: string;
    overMqtt?: boolean;
    canCancel: boolean;
    canDelete: boolean;
    isReacting?: (emoji?: string) => boolean;
    isCanceling?: (commandId: string) => boolean;
    onreact: (emoji: string) => Promise<boolean> | void;
    oncancel: (commandId: string) => Promise<boolean> | void;
    ondelete: (target: Message) => void;
    onannounce?: (text: string) => void;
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

  function receptionSummary(item: Message): string {
    const parts: string[] = [];
    if (item.delivery) {
      parts.push(deliveryLabel(item.delivery));
      const detail = deliveryDetail(item.delivery);
      if (detail) parts.push(detail);
    }
    const first = item.receptions[0];
    if (first) {
      const hop =
        first.hops_away === null
          ? ""
          : first.hops_away === 0
            ? "direct"
            : pluralize(first.hops_away, "hop");
      const signalParts = [
        hop,
        first.via_mqtt ? "over MQTT" : "",
        first.snr_db === null ? "" : `SNR ${first.snr_db} dB`,
        first.rssi_dbm === null ? "" : `RSSI ${first.rssi_dbm} dBm`,
        first.ingest_class === "live"
          ? ""
          : ingestClassLabel(first.ingest_class),
      ].filter(Boolean);
      if (signalParts.length) parts.push(signalParts.join(", "));
    }
    if (!parts.length) parts.push(dateTime(item.at));
    return parts.join(" · ");
  }

  async function sendEmoji(emoji: string): Promise<void> {
    if (hasOwnReaction(reactions, emoji)) {
      whoKey = `text:${emoji}`;
      trayOpen = false;
      onannounce?.(`You already sent ${emoji}.`);
      await tick();
      whoCloseBtn?.focus();
      return;
    }
    const sent = await onreact(emoji);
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
          `[data-rx-pill="${CSS.escape(`${messageId}:${key}`)}"]`,
        )
        ?.focus();
    });
  }

  function onTrayKeyDown(event: KeyboardEvent): void {
    if (event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    closeTray();
  }

  function onWhoKeyDown(event: KeyboardEvent): void {
    if (event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    closeWho();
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
        data-rx-pill={`${messageId}:${group.key}`}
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
    onkeydown={onTrayKeyDown}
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
          disabled={isReacting(option.emoji)}
          aria-busy={isReacting(option.emoji) || undefined}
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
      Sent by radio{overMqtt ? " and over MQTT" : ""}{radioName
        ? ` from ${radioName}`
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
            aria-label="Any emoji or short reaction"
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
            pending={customCheck.valid && isReacting(customCheck.text)}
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
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes Who reacted drawer) -->
  <div
    class="message-drawer"
    role="region"
    aria-label={whoGroup.failed
      ? `${whoGroup.label} Not sent`
      : `${whoGroup.label} Who reacted`}
    onkeydown={onWhoKeyDown}
  >
    <div class="message-drawer-head">
      <p class="message-drawer-title">
        {whoGroup.label}
        {whoGroup.failed ? "Not sent" : "Who reacted"} ({whoGroup.items.length})
      </p>
      <button
        bind:this={whoCloseBtn}
        type="button"
        class="messages-icon-btn"
        aria-label="Close who reacted"
        onclick={closeWho}
      >
        <MessageIcon name="close" />
      </button>
    </div>
    <ul class="message-who-list">
      {#each whoGroup.items as item (item.id)}
        <li class="message-who-row">
          <div class="message-who-info">
            <p class="message-who-sender">
              <bdi>{nodeName(item.sender)}</bdi>{item.outgoing ? " (you)" : ""}
            </p>
            <p class="metadata">{receptionSummary(item)}</p>
            {#if item.conflicting}
              <p class="message-warning">
                Another packet had the same sender and number, but different
                text. This is the first one that arrived.
              </p>
            {/if}
          </div>
          <div class="message-who-actions">
            {#if canCancel && item.delivery?.state === "waiting"}
              <Button
                variant="quiet"
                pending={isCanceling(item.delivery.command_id)}
                onclick={() =>
                  item.delivery && void oncancel(item.delivery.command_id)}
              >
                Cancel
              </Button>
            {/if}
            {#if canDelete && item.text !== null}
              <Button variant="quiet" onclick={() => ondelete(item)}>
                Delete reaction
              </Button>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  </div>
{/if}
