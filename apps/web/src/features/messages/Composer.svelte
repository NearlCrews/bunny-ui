<script lang="ts">
  import { onMount, tick } from "svelte";
  import { mayHaveArrived } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import type { Conversation, MessageSenders } from "../../shared/messages-api";
  import {
    byteLength,
    fitText,
    fullWords,
    limitField,
    normalizeMessageText,
  } from "../../shared/text-limit";
  import Button from "../../ui/Button.svelte";
  import Icon from "../../ui/Icon.svelte";
  import ComposerPopover, {
    type ComposerMoreTab,
    type MentionCandidate,
  } from "./ComposerPopover.svelte";
  import {
    dismissRetryNotice,
    editDraft,
    type MessageDraft,
    resolveSendAttempt,
    type SendAttempt,
  } from "./draft";
  import { conversationTitle, reasonLabel } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageText from "./MessageText.svelte";

  let {
    textId,
    conversation,
    senders,
    canSend,
    mentions = [],
    draft = $bindable(),
    pending = $bindable(false),
    onsend,
    onerror,
    onjump,
  }: {
    textId: string;
    conversation: Conversation;
    senders: MessageSenders | null;
    canSend: boolean;
    mentions?: readonly MentionCandidate[];
    draft: MessageDraft;
    pending?: boolean;
    onsend: (
      text: string,
      replyTo: string | null,
      tapback: boolean,
      attempt: SendAttempt,
    ) => Promise<void>;
    /** Handles a failure and returns what to show. */
    onerror: (failure: unknown) => string;
    onjump?: (messageId: string) => void;
  } = $props();

  let formEl = $state<HTMLFormElement>();
  let textarea = $state<HTMLTextAreaElement>();
  let moreBtn = $state<HTMLButtonElement>();
  let emojiBtn = $state<HTMLButtonElement>();
  let radioBtn = $state<HTMLButtonElement>();
  let error = $state("");
  let status = $state("");
  let openPopover = $state<"more" | "radio" | null>(null);
  let moreTab = $state<ComposerMoreTab>("emoji");
  let mentionStart = $state(-1);
  let mentionFilter = $state("");
  let popoverOpener = $state<"more" | "emoji" | "radio" | "textarea">("more");
  let desktopFine = $state(false);

  const limit = $derived(senders?.max_bytes ?? 200);
  const usedBytes = $derived(byteLength(draft.text));
  const remainingBytes = $derived(Math.max(0, limit - usedBytes));
  const tooLong = $derived(usedBytes > limit);
  const radio = $derived(
    senders?.senders.find((item) => item.source_id === draft.sourceId),
  );
  const target = $derived(
    conversation.channel || conversationTitle(conversation),
  );
  const invitation = $derived(
    conversation.kind === "channel" ? "Message everyone on " : "Message ",
  );
  const showRadioButton = $derived(
    Boolean(
      senders &&
      (senders.senders.length > 1 ||
        (draft.attempt && !radio && senders.senders.length)),
    ),
  );
  const blocked = $derived.by(() => {
    if (!canSend) return "Your account cannot send messages.";
    if (!senders)
      return "BunnyUI does not know yet which radios this conversation has.";
    if (senders.paused) return reasonLabel("transmissions_paused");
    if (!radio && draft.attempt)
      return "The radio used for the last attempt is unavailable. Check the conversation before choosing another radio.";
    if (!radio)
      return conversation.kind === "channel"
        ? "No connected radio has this channel."
        : "The radio of this conversation is no longer connected.";
    return radio.reason ? reasonLabel(radio.reason) : "";
  });

  /** The field is as high as its text. The styles say the least and the most. */
  function syncHeight(): void {
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${textarea.scrollHeight}px`;
  }

  onMount(() => {
    const query = window.matchMedia("(min-width: 48rem) and (pointer: fine)");
    desktopFine = query.matches;
    const onChange = (event: MediaQueryListEvent): void => {
      desktopFine = event.matches;
    };
    const onPointerDown = (event: PointerEvent): void => {
      if (!openPopover || !(event.target instanceof Node)) return;
      if (!formEl?.contains(event.target)) {
        openPopover = null;
        mentionStart = -1;
        mentionFilter = "";
      }
    };
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== "Escape" || !openPopover) return;
      event.preventDefault();
      event.stopPropagation();
      closePopover(true);
    };
    query.addEventListener("change", onChange);
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    syncHeight();
    return () => {
      query.removeEventListener("change", onChange);
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  });

  $effect(() => {
    void draft.text;
    syncHeight();
  });

  function edit(changes: Partial<MessageDraft>): void {
    if (pending) return;
    error = "";
    status = "";
    // Another message needs another request key.
    draft = editDraft(draft, changes);
  }

  function dismissNotice(): void {
    if (pending) return;
    draft = dismissRetryNotice(draft);
  }

  function closePopover(restoreFocus = false): void {
    const opener = popoverOpener;
    openPopover = null;
    mentionStart = -1;
    mentionFilter = "";
    if (!restoreFocus) return;
    void tick().then(() => {
      if (opener === "more") moreBtn?.focus();
      else if (opener === "emoji") emojiBtn?.focus();
      else if (opener === "radio") radioBtn?.focus();
      else textarea?.focus();
    });
  }

  const opened = (kind: typeof popoverOpener): boolean =>
    Boolean(openPopover) && popoverOpener === kind;

  function togglePopover(kind: "more" | "emoji" | "radio"): void {
    if (pending) return;
    if (opened(kind)) {
      closePopover(false);
      return;
    }
    popoverOpener = kind;
    mentionStart = -1;
    mentionFilter = "";
    if (kind === "emoji") moreTab = "emoji";
    openPopover = kind === "radio" ? "radio" : "more";
  }

  function handleInput(field: HTMLTextAreaElement): void {
    const raw = field.value;
    const rawCaret = field.selectionEnd ?? raw.length;
    const normalized = normalizeMessageText(raw);
    if (normalized !== raw) {
      const nextCaret = normalizeMessageText(raw.slice(0, rawCaret)).length;
      field.value = normalized;
      field.setSelectionRange(nextCaret, nextCaret);
    }
    const text = limitField(field, draft.text, limit);
    edit({ text });
    const caret = field.selectionEnd ?? text.length;
    const beforeCaret = text.slice(0, caret);
    const match = beforeCaret.match(/(^|\s)@([a-zA-Z0-9 ._-]{0,20})$/);
    if (match && mentions.length) {
      mentionStart = beforeCaret.length - (match[2]?.length ?? 0) - 1;
      mentionFilter = match[2] ?? "";
      moreTab = "mention";
      if (openPopover !== "more") {
        popoverOpener = "textarea";
        openPopover = "more";
      }
    } else if (openPopover === "more" && mentionStart >= 0) {
      mentionStart = -1;
      mentionFilter = "";
      openPopover = null;
    }
    syncHeight();
  }

  function insertAtCursor(snippet: string, replaceFrom = -1): void {
    if (pending || !textarea) return;
    const start =
      replaceFrom >= 0
        ? replaceFrom
        : (textarea.selectionStart ?? draft.text.length);
    const end = textarea.selectionEnd ?? draft.text.length;
    let next = normalizeMessageText(
      draft.text.slice(0, start) + snippet + draft.text.slice(end),
    );
    let caret = start + snippet.length;
    const most = Math.max(limit, byteLength(draft.text));
    if (byteLength(next) > most) {
      const fitted = fitText(next, caret, most);
      next = fitted.text;
      caret = fitted.caret;
    }
    edit({ text: next });
    openPopover = null;
    mentionStart = -1;
    mentionFilter = "";
    void tick().then(() => {
      if (!textarea) return;
      textarea.focus();
      textarea.setSelectionRange(caret, caret);
      syncHeight();
    });
  }

  function handleKeyDown(event: KeyboardEvent): void {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key !== "Enter") return;
    const sendOnEnter =
      (!event.shiftKey &&
        !event.altKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        desktopFine) ||
      event.ctrlKey ||
      event.metaKey;
    if (!sendOnEnter) return;
    event.preventDefault();
    void keepFocus(submit, [elementById(textId)]);
  }

  async function submit(): Promise<void> {
    if (pending || blocked || tooLong || !senders) return;
    const normalized = normalizeMessageText(draft.text);
    if (!normalized.trim()) {
      error = "Enter a message.";
      document.getElementById(textId)?.focus();
      return;
    }
    // A repeated attempt has the same key, so the message can leave only once.
    const attempt = resolveSendAttempt(draft, senders.epoch);
    draft = { ...draft, text: normalized, attempt };
    pending = true;
    openPopover = null;
    error = status = "";
    try {
      await onsend(normalized, draft.replyTo?.id ?? null, false, attempt);
      if (draft.attempt?.key !== attempt.key) return;
      draft = {
        ...draft,
        text: "",
        replyTo: null,
        retryMode: null,
        attempt: null,
      };
      status = "Message queued.";
    } catch (failure) {
      if (draft.attempt?.key !== attempt.key) return;
      if (!mayHaveArrived(failure)) draft = { ...draft, attempt: null };
      error = onerror(failure);
    } finally {
      pending = false;
    }
  }
</script>

<form
  bind:this={formEl}
  data-text="kept"
  class="messages-composer"
  aria-label="New message"
  onsubmit={(event) => {
    event.preventDefault();
    void keepFocus(submit, [elementById(textId)]);
  }}
>
  {#if openPopover}
    <ComposerPopover
      id={`${textId}-popover`}
      mode={openPopover}
      bind:tab={moreTab}
      {remainingBytes}
      {mentions}
      {mentionFilter}
      senders={senders?.senders ?? []}
      selectedSourceId={draft.sourceId}
      unavailablePrevious={Boolean(draft.attempt && !radio)}
      oninsert={(value, kind) => {
        if (kind === "emoji") insertAtCursor(value);
        else if (kind === "quick") {
          const prefix =
            draft.text.trim() && !draft.text.endsWith(" ") ? " " : "";
          insertAtCursor(`${prefix}${value}`);
        } else insertAtCursor(`@${value} `, mentionStart);
      }}
      onselectradio={(sourceId, name) => {
        edit({ sourceId });
        closePopover(true);
        status = `Sending radio changed to ${name}.`;
      }}
    />
  {/if}

  {#if draft.replyTo}
    <div class="messages-reply">
      <button
        type="button"
        class="messages-reply-jump"
        onclick={() => draft.replyTo && onjump?.(draft.replyTo.id)}
      >
        <span class="messages-reply-who">
          Replying to <bdi>{draft.replyTo.name}</bdi>
        </span>
        {#if draft.replyTo.snippet}
          <span class="messages-reply-snippet" dir="auto">
            <MessageText text={draft.replyTo.snippet} />
          </span>
        {/if}
      </button>
      <button
        type="button"
        class="messages-icon-btn"
        aria-label="Remove reply"
        data-tip="Remove reply"
        disabled={pending}
        onclick={() =>
          void keepFocus(() => {
            edit({ replyTo: null });
            status = "Reply removed.";
          }, [elementById(textId)])}
      >
        <MessageIcon name="close" />
      </button>
    </div>
  {/if}

  {#if draft.retryMode}
    <div
      class={[
        "messages-retry-banner",
        { "is-attention": draft.retryMode === "duplicate" },
      ]}
      role="note"
    >
      <span>
        {#if draft.retryMode === "safe"}
          Editing a message that did not leave the radio.
        {:else}
          Sending again transmits a second message.
          <bdi>{conversationTitle(conversation)}</bdi> may see it twice.
        {/if}
      </span>
      <button
        type="button"
        class="messages-icon-btn"
        aria-label="Dismiss notice"
        data-tip="Dismiss notice"
        onclick={dismissNotice}
      >
        <MessageIcon name="close" />
      </button>
    </div>
  {/if}

  {#if draft.attempt && !pending}
    <p class="messages-retry-banner is-attention" role="note">
      BunnyUI did not get an answer. Press Send to retry safely without sending
      a duplicate, or edit the text to start a new message.
    </p>
  {/if}

  <div class={["messages-frame", { "is-full": remainingBytes === 0 }]}>
    <label for={textId} class="sr-only">{invitation}<bdi>{target}</bdi></label>
    <textarea
      bind:this={textarea}
      id={textId}
      class="messages-input"
      rows="1"
      placeholder={invitation + target}
      readonly={pending}
      disabled={!canSend}
      aria-invalid={error || tooLong ? "true" : undefined}
      aria-describedby={`${textId}-size ${textId}-full ${textId}-blocked ${textId}-error`}
      value={draft.text}
      oninput={(event) => handleInput(event.currentTarget)}
      onkeydown={handleKeyDown}></textarea>
    <div class="messages-composer-row">
      <button
        bind:this={moreBtn}
        type="button"
        class="messages-icon-btn"
        aria-label="Insert emoji, quick reply, or mention"
        aria-expanded={opened("more")}
        aria-controls={`${textId}-popover`}
        data-tip="Insert emoji, quick reply, or mention"
        disabled={!canSend || pending}
        onclick={() => togglePopover("more")}
      >
        <Icon name="plus" />
      </button>
      <button
        bind:this={emojiBtn}
        type="button"
        class="messages-icon-btn"
        aria-label="Insert emoji"
        aria-expanded={opened("emoji")}
        aria-controls={`${textId}-popover`}
        data-tip="Insert emoji"
        disabled={!canSend || pending}
        onclick={() => togglePopover("emoji")}
      >
        <MessageIcon name="smile" />
      </button>
      {#if showRadioButton}
        <button
          bind:this={radioBtn}
          type="button"
          class={["messages-radio-btn", { "is-blocked": !radio?.ready }]}
          aria-expanded={opened("radio")}
          aria-controls={`${textId}-popover`}
          disabled={pending}
          onclick={() => togglePopover("radio")}
        >
          <span>
            {#if radio}
              From <bdi>{radio.name}</bdi>{radio.over_mqtt ? " (via MQTT)" : ""}
            {:else}
              Previously used radio (unavailable)
            {/if}
          </span>
          <Icon name="down" />
        </button>
      {/if}
      <!-- The field names this line as its description, so typing does not announce every number. -->
      <p
        id={`${textId}-size`}
        class={["messages-byte-count", { "is-warn": remainingBytes <= 30 }]}
      >
        {remainingBytes} left
      </p>
      <Button
        type="submit"
        variant="primary"
        class="messages-send-btn"
        {pending}
        disabled={Boolean(blocked) || tooLong}
        data-tip={desktopFine
          ? "Enter to send, Shift+Enter for a new line"
          : undefined}
      >
        {pending ? "Sending…" : draft.replyTo ? "Send reply" : "Send"}
      </Button>
    </div>
  </div>
  <p id={`${textId}-full`} class="field-error">
    {fullWords(draft.text, limit)}
  </p>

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
