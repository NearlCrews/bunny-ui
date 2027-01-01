<script lang="ts">
  import { dateTime, pluralize } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import { ingestClassLabel } from "../../shared/record-labels";
  import Button from "../../ui/Button.svelte";
  import { nodeName } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";

  let {
    message,
    canDelete,
    ondelete,
    onclose,
  }: {
    message: Message;
    canDelete: boolean;
    ondelete: (target: Message) => void;
    onclose?: () => void;
  } = $props();

  const origins: Partial<Record<Message["origin"], string>> = {
    app: "Sent from a connected app",
    rule: "Sent by a rule",
    web: "Sent from BunnyUI",
  };

  function onDrawerKeyDown(event: KeyboardEvent): void {
    if (event.key !== "Escape" || !onclose) return;
    event.preventDefault();
    event.stopPropagation();
    onclose();
  }
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape closes details drawer) -->
<div
  class="message-drawer"
  role="region"
  aria-label="Message details"
  onkeydown={onDrawerKeyDown}
>
  <div class="message-drawer-head">
    <p class="message-drawer-title">Message details</p>
    {#if onclose}
      <button
        type="button"
        class="messages-icon-btn"
        aria-label="Close details"
        onclick={onclose}
      >
        <MessageIcon name="close" />
      </button>
    {/if}
  </div>
  <dl class="fact-rows message-facts">
    <div>
      <dt>Sender</dt>
      <dd><bdi>{nodeName(message.sender)}</bdi></dd>
    </div>
    <div>
      <dt>Time</dt>
      <dd>
        {[dateTime(message.at), origins[message.origin]]
          .filter(Boolean)
          .join(", ")}
      </dd>
    </div>
    {#if message.verified}
      <div>
        <dt>Key</dt>
        <dd class="message-verified">Verified sender</dd>
      </div>
    {/if}
    {#if message.receptions.length}
      <div>
        <dt>Heard by</dt>
        <dd>
          <ul class="message-receptions" aria-label="Heard by">
            {#each message.receptions as item (item.source_id)}
              <li>
                <bdi>{item.source_name ?? item.source_id}</bdi>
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
        </dd>
      </div>
    {/if}
    {#if message.decoding}
      <div>
        <dt>Decoded later</dt>
        <dd class="metadata">
          Decoded later, on {dateTime(message.decoding.at)}, with version
          {message.decoding.key_revision} of the channel password. Job
          <code>{message.decoding.job_id}</code>
        </dd>
      </div>
    {/if}
  </dl>
  {#if canDelete && message.text !== null}
    <div class="message-drawer-actions">
      <Button onclick={() => ondelete(message)}>Delete message</Button>
    </div>
  {/if}
</div>
