<script lang="ts">
  import { dateTime } from "../../shared/format";
  import type { Message } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import {
    buildDeliveryTrace,
    deliveryNote,
    getDeliveryContext,
    resolveDeliveryContext,
  } from "./delivery-trace";
  import DeliveryTrace from "./DeliveryTrace.svelte";
  import { deliveryLabel, nodeName, receptionLine } from "./labels";
  import MessageDrawer from "./MessageDrawer.svelte";

  let {
    message,
    canDelete,
    ondelete,
    onclose,
  }: {
    message: Message;
    canDelete: boolean;
    ondelete: (target: Message) => void;
    onclose: () => void;
  } = $props();

  const ctx = getDeliveryContext();
  const viewContext = $derived(resolveDeliveryContext(ctx));
  const delivery = $derived(message.delivery);
  const deliverySentence = $derived(
    delivery ? deliveryNote(message, viewContext) : "",
  );
  const traceSteps = $derived(
    delivery ? buildDeliveryTrace(message, viewContext) : [],
  );

  const origins: Partial<Record<Message["origin"], string>> = {
    app: "Sent from a connected app",
    rule: "Sent by a rule",
    web: "Sent from BunnyUI",
  };
</script>

<MessageDrawer label="Message details" closeLabel="Close details" {onclose}>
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
    {#if delivery}
      <div>
        <dt>Delivery</dt>
        <dd>
          <p>{deliveryLabel(delivery)}</p>
          {#if deliverySentence}
            <p class="metadata">{deliverySentence}</p>
          {/if}
        </dd>
      </div>
      {#if traceSteps.length}
        <div>
          <dt>What happened</dt>
          <dd>
            <DeliveryTrace steps={traceSteps} />
          </dd>
        </div>
      {/if}
    {/if}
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
                <span class="metadata">{receptionLine(item, true)}</span>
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
</MessageDrawer>
