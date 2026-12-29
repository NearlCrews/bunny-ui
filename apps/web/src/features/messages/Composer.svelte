<script lang="ts">
  import { mayHaveArrived } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import type { Conversation, MessageSenders } from "../../shared/messages-api";
  import { byteLength, limitField } from "../../shared/text-limit";
  import Button from "../../ui/Button.svelte";
  import TextCount from "../../ui/TextCount.svelte";
  import type { MessageDraft } from "./draft";
  import { conversationTitle, reasonLabel } from "./labels";

  let {
    textId,
    conversation,
    senders,
    canSend,
    draft = $bindable(),
    pending = $bindable(false),
    onsend,
    onerror,
  }: {
    textId: string;
    conversation: Conversation;
    senders: MessageSenders | null;
    canSend: boolean;
    draft: MessageDraft;
    pending?: boolean;
    onsend: (
      text: string,
      replyTo: string | null,
      tapback: boolean,
      key: string,
    ) => Promise<void>;
    /** Handles a failure and returns what to show. */
    onerror: (failure: unknown) => string;
  } = $props();

  let error = $state("");
  let status = $state("");
  const limit = $derived(senders?.max_bytes ?? 200);
  const radio = $derived(
    senders?.senders.find((item) => item.source_id === draft.sourceId),
  );
  const blocked = $derived.by(() => {
    if (!canSend) return "Your account cannot send messages.";
    if (!senders)
      return "BunnyUI does not know yet which radios this conversation has.";
    if (senders.paused) return reasonLabel("transmissions_paused");
    if (!radio)
      return conversation.kind === "channel"
        ? "No connected radio has this channel."
        : "The radio of this conversation is no longer connected.";
    return radio.reason ? reasonLabel(radio.reason) : "";
  });
  const tooLong = $derived(byteLength(draft.text) > limit);

  function edit(changes: Partial<MessageDraft>): void {
    if (pending) return;
    error = "";
    status = "";
    // Another message needs another request key.
    draft = { ...draft, key: "", ...changes };
  }

  async function submit(): Promise<void> {
    if (pending || blocked || tooLong) return;
    if (!draft.text.trim()) {
      error = "Enter a message.";
      document.getElementById(textId)?.focus();
      return;
    }
    // A repeated attempt has the same key, so the message can leave only once.
    const key = draft.key || crypto.randomUUID();
    draft = { ...draft, key };
    pending = true;
    error = status = "";
    try {
      await onsend(draft.text, draft.replyTo?.id ?? null, false, key);
      if (draft.key !== key) return;
      draft = { ...draft, text: "", replyTo: null, key: "" };
      status = "Message queued.";
    } catch (failure) {
      if (draft.key !== key) return;
      if (!mayHaveArrived(failure)) draft = { ...draft, key: "" };
      error = onerror(failure);
    } finally {
      pending = false;
    }
  }
</script>

<form
  data-text="kept"
  class="messages-composer"
  aria-label="New message"
  onsubmit={(event) => {
    event.preventDefault();
    void keepFocus(submit, [elementById(textId)]);
  }}
>
  {#if draft.replyTo}
    <p class="messages-reply">
      Reply to <bdi>{draft.replyTo.name}</bdi>
      <Button
        variant="quiet"
        disabled={pending}
        onclick={() =>
          void keepFocus(() => edit({ replyTo: null }), [elementById(textId)])}
      >
        Remove reply
      </Button>
    </p>
  {/if}
  {#if senders && senders.senders.length > 1}
    <div class="ui-field">
      <label for={`${textId}-radio`}>Send from</label>
      <select
        id={`${textId}-radio`}
        disabled={pending}
        bind:value={() => draft.sourceId, (sourceId) => edit({ sourceId })}
      >
        {#each senders.senders as item (item.source_id)}<option
            value={item.source_id}
          >
            {item.name}{item.ready ? "" : " (cannot send now)"}
          </option>{/each}
      </select>
    </div>
  {/if}
  <div class="ui-field">
    <label for={textId}>
      Message {conversation.kind === "channel" ? "everyone on " : ""}<bdi>
        {conversation.channel || conversationTitle(conversation)}
      </bdi>
    </label>
    <div class="field-row">
      <textarea
        id={textId}
        rows="1"
        readonly={pending}
        disabled={!canSend}
        aria-invalid={error || tooLong ? "true" : undefined}
        aria-describedby={`${textId}-size ${textId}-blocked ${textId}-error`}
        value={draft.text}
        oninput={(event) =>
          edit({ text: limitField(event.currentTarget, draft.text, limit) })}
      ></textarea>
      <Button
        type="submit"
        variant="primary"
        {pending}
        disabled={Boolean(blocked) || tooLong}
      >
        {pending ? "Sending…" : draft.replyTo ? "Send reply" : "Send"}
      </Button>
    </div>
    <TextCount id={`${textId}-size`} text={draft.text} {limit} />
  </div>
  <!-- The notice above this form says the pause, with its button. -->
  <p
    id={`${textId}-blocked`}
    class={["messages-blocked", { "sr-only": canSend && senders?.paused }]}
  >
    {blocked ? `Cannot send: ${blocked}` : ""}
  </p>
  <p id={`${textId}-error`} class="field-error" role="alert">{error}</p>
  <p class="sr-only" role="status">{status}</p>
</form>
