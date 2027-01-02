<script lang="ts">
  import type { Message } from "../../shared/messages-api";
  import { nodeName, textLabel } from "./labels";
  import MessageText from "./MessageText.svelte";
  import { useThreadView } from "./thread-view.svelte";

  let {
    message,
    answered,
    onjump,
  }: {
    message: Message;
    answered: Message | undefined;
    onjump?: (messageId: string) => void;
  } = $props();

  const threadView = useThreadView();
  const preview = $derived(answered ?? message.reply_preview);
  const targetId = $derived(preview?.id ?? message.reply_to);

  function jump(): void {
    if (!targetId || !onjump) return;
    threadView?.noteJumpFrom(message.id);
    onjump(targetId);
  }
</script>

{#if message.answers_packet}
  {#if preview && targetId}
    <button
      type="button"
      class="reply-quote-btn"
      disabled={!onjump}
      onclick={jump}
    >
      <span class="sr-only">
        {message.tapback ? "Reaction to" : "Reply to"}
      </span>
      <bdi class="reply-quote-sender">{nodeName(preview.sender)}</bdi>
      <MessageText text={preview.text ?? textLabel(preview)} />
    </button>
  {:else}
    <div class="reply-quote-unreceived">
      <p class="reply-quote-unreceived-title">
        {message.tapback ? "Reaction to" : "Reply to"} an earlier message
      </p>
      <p class="reply-quote-unreceived-note">
        The original packet was not received by this server.
      </p>
    </div>
  {/if}
{/if}
