<script lang="ts">
  import { shortTime } from "../../shared/format";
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
  const loaded = $derived(Boolean(answered));
  const targetId = $derived(preview?.id ?? message.reply_to);
  const when = $derived(preview ? shortTime(preview.at, new Date(), true) : "");
  const body = $derived(preview ? (preview.text ?? textLabel(preview)) : "");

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
      <span class="reply-quote-head">
        <span class="reply-quote-meta">
          <span class="sr-only">
            {message.tapback ? "Reaction to" : "Reply to"}
          </span>
          <bdi class="reply-quote-sender">{nodeName(preview.sender)}</bdi>,
          <span class="reply-quote-time">{when}</span>
        </span>
        {#if onjump}
          <span class="reply-quote-action">
            {loaded ? "Jump" : "Load and jump"}
          </span>
        {/if}
      </span>
      <span
        class={[
          "reply-quote-body",
          { "reply-quote-missing": preview.text === null },
        ]}
      >
        <bdi><MessageText text={body} /></bdi>
      </span>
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
