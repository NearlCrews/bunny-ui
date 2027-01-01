<script lang="ts">
  import type { Message } from "../../shared/messages-api";
  import Button from "../../ui/Button.svelte";
  import { deliveryDetail, deliveryFailed } from "./labels";

  let {
    message,
    canCancel,
    canceling = false,
    oncancel,
  }: {
    message: Message;
    canCancel: boolean;
    canceling?: boolean;
    oncancel: (commandId: string) => void;
  } = $props();

  const delivery = $derived(message.delivery);
</script>

{#if delivery && deliveryDetail(delivery)}
  <p
    class={["metadata", { "message-warning": deliveryFailed(delivery.state) }]}
  >
    {deliveryDetail(delivery)}
  </p>
{/if}
{#if canCancel && delivery?.state === "waiting"}
  <Button
    variant="quiet"
    pending={canceling}
    onclick={() => oncancel(delivery.command_id)}
  >
    Cancel message
  </Button>
{/if}
