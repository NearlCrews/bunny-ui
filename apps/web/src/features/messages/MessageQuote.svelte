<script lang="ts">
  import type { Message } from "../../shared/messages-api";
  import { nodeName, textLabel } from "./labels";

  let {
    message,
    answered,
    onjump: _onjump,
  }: {
    message: Message;
    answered: Message | undefined;
    onjump?: (messageId: string) => void;
  } = $props();
</script>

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
