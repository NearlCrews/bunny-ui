<script lang="ts">
  import {
    dateTime,
    pluralize,
    shortTime,
    timeZoneName,
  } from "../../shared/format";
  import { ingestClassLabel } from "../../shared/record-labels";
  import type { Message, MessageDelivery } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import {
    deliveryDetail,
    deliveryFailed,
    deliveryLabel,
    nodeName,
    textLabel,
  } from "./labels";

  let {
    message,
    answered,
    tapbacks,
    canAct,
    canCancel,
    canDelete,
    busy,
    sending = false,
    onreply,
    onreact,
    oncancel,
    ondelete,
  }: {
    message: Message;
    /** The message that this one answers, when it is loaded. */
    answered: Message | undefined;
    tapbacks: readonly Message[];
    /** Whether a radio can send an answer now. */
    canAct: boolean;
    canCancel: boolean;
    canDelete: boolean;
    /** A reaction or a cancellation is on its way. */
    busy: boolean;
    sending?: boolean;
    onreply: () => void;
    onreact: (emoji: string) => void;
    oncancel: (commandId: string) => void;
    ondelete: (target: Message) => void;
  } = $props();

  const EMOJI = [
    ["👍", "Thumbs up"],
    ["👎", "Thumbs down"],
    ["❤️", "Heart"],
    ["😂", "Laughter"],
    ["‼️", "Exclamation"],
    ["❓", "Question"],
  ] as const;
  const origins: Partial<Record<Message["origin"], string>> = {
    app: "Sent from a connected app",
    rule: "Sent by a rule",
    web: "Sent from BunnyUI",
  };
  const name = $derived(nodeName(message.sender));
  const delivery = $derived(message.delivery);
  const time = $derived(
    `${delivery ? `${deliveryLabel(delivery)}, ` : ""}${shortTime(message.at, new Date(), true)} ${timeZoneName(message.at)}`,
  );
  // Others know a message only by its packet, which one that never left does not have.
  const answerable = $derived(
    canAct &&
      (!delivery ||
        ["sent", "delivered", "no_confirmation"].includes(delivery.state)),
  );
</script>

{#snippet cancel(sent: MessageDelivery | null, label: string)}
  {#if canCancel && sent?.state === "waiting"}<Button
      variant="quiet"
      disabled={busy}
      onclick={() => oncancel(sent.command_id)}
    >
      {label}
    </Button>{/if}
{/snippet}

{#snippet conflict()}
  <p class="message-warning">
    Another packet had the same sender and number, but different text. This is
    the first one that arrived.
  </p>
{/snippet}

{#snippet facts(entry: Message)}
  <p class="metadata">
    {[dateTime(entry.at), origins[entry.origin]].filter(Boolean).join(", ")}
    {#if entry.outgoing}from <bdi>{nodeName(entry.sender)}</bdi>{/if}
  </p>
  {#if entry.verified}<p class="message-verified">Verified sender</p>{/if}
  {#if entry.receptions.length}
    <ul class="message-receptions" aria-label="Heard by">
      {#each entry.receptions as item (item.source_id)}
        <li>
          Heard by <bdi>{item.source_name ?? item.source_id}</bdi>
          <span class="metadata">
            {[
              dateTime(item.received_at),
              item.hops_away === null
                ? ""
                : item.hops_away === 0
                  ? "direct"
                  : pluralize(item.hops_away, "hop"),
              item.via_mqtt ? "over MQTT" : "",
              item.snr_db === null ? "" : `SNR ${item.snr_db} dB`,
              item.rssi_dbm === null ? "" : `RSSI ${item.rssi_dbm} dBm`,
              item.ingest_class === "live"
                ? ""
                : ingestClassLabel(item.ingest_class),
            ]
              .filter(Boolean)
              .join(", ")}
          </span>
        </li>
      {/each}
    </ul>
  {/if}
  {#if entry.decoding}<p class="metadata">
      Decoded later, on {dateTime(entry.decoding.at)}, with version {entry
        .decoding.key_revision} of the channel password. Job
      <code>{entry.decoding.job_id}</code>
    </p>{/if}
{/snippet}

<li class={["message", { "message-own": message.outgoing }]}>
  <p class={message.outgoing ? "sr-only" : "message-sender"}>
    <bdi>{name}</bdi>
  </p>
  <div class="message-bubble">
    {#if message.answers_packet}
      <p class="message-quote">
        {#if answered}<span class="sr-only">
            {message.tapback ? "Reaction to" : "Reply to"}
          </span>
          <bdi>{nodeName(answered.sender)}</bdi>:
          <bdi>{answered.text ?? textLabel(answered)}</bdi>
        {:else}{message.tapback ? "Reaction to" : "Reply to"} an earlier message{/if}
      </p>
    {/if}
    {#if message.text === null}
      <p class="metadata">{textLabel(message)}</p>
    {:else}
      <p class="message-text" dir="auto">{message.text}</p>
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
          {@render cancel(tapback.delivery, "Cancel reaction")}
        </li>{/each}
    </ul>
  {/if}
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
            disabled={busy}
            aria-label={`Send reaction: ${label}`}
            data-tip={label}
            onclick={() => onreact(emoji)}
          >
            {emoji}
          </Button>{/each}
      </div>
    {/if}
    {@render facts(message)}
    {#if canDelete && message.text !== null}<Button
        onclick={() => ondelete(message)}
      >
        Delete message
      </Button>{/if}
    {#each tapbacks as tapback (tapback.id)}
      <div
        class="message-details-part"
        role="group"
        aria-label={`Reaction from ${nodeName(tapback.sender)}`}
      >
        <p>
          {tapback.text ?? "Reaction"} <bdi>{nodeName(tapback.sender)}</bdi>
        </p>
        {@render facts(tapback)}
        {#if canDelete && tapback.text !== null}<Button
            onclick={() => ondelete(tapback)}
          >
            Delete reaction
          </Button>{/if}
      </div>
    {/each}
  </details>
  {#if message.conflicting}{@render conflict()}{/if}
  {#if delivery && deliveryDetail(delivery)}
    <p
      class={[
        "metadata",
        { "message-warning": deliveryFailed(delivery.state) },
      ]}
    >
      {deliveryDetail(delivery)}
    </p>
  {/if}
  {@render cancel(delivery, "Cancel message")}
</li>
