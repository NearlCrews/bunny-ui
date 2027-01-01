<script lang="ts">
  import { dateTime, pluralize } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { ingestClassLabel } from "../../shared/record-labels";
  import Button from "../../ui/Button.svelte";
  import { nodeName } from "./labels";

  let {
    message,
    tapbacks = [],
    canDelete,
    ondelete,
  }: {
    message: Message;
    tapbacks?: readonly Message[];
    canDelete: boolean;
    ondelete: (target: Message) => void;
  } = $props();

  const origins: Partial<Record<Message["origin"], string>> = {
    app: "Sent from a connected app",
    rule: "Sent by a rule",
    web: "Sent from BunnyUI",
  };
</script>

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

{@render facts(message)}
{#if canDelete && message.text !== null}
  <Button onclick={() => ondelete(message)}>Delete message</Button>
{/if}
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
    {#if canDelete && tapback.text !== null}
      <Button onclick={() => ondelete(tapback)}>Delete reaction</Button>
    {/if}
  </div>
{/each}
