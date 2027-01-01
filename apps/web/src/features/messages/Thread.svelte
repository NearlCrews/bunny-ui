<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { isPermissionDenied } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { pluralize } from "../../shared/format";
  import { createMessageChangeTracker } from "../../shared/message-change";
  import type {
    Conversation,
    Message,
    MessageReaction,
  } from "../../shared/messages-api";
  import { turnOnSending } from "../../shared/sending";
  import type { Snapshot } from "../../shared/types";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Notice from "../../ui/Notice.svelte";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import { createMinuteClock } from "./clock.svelte";
  import Composer from "./Composer.svelte";
  import type { MentionCandidate } from "./ComposerPopover.svelte";
  import ConversationStorage from "./ConversationStorage.svelte";
  import {
    editDraft,
    emptyDraft,
    type MessageDraft,
    type MessageDrafts,
    type SendAttempt,
  } from "./draft";
  import { setDeliveryContext } from "./delivery-trace";
  import {
    conversationTitle,
    nodeName,
    readersLine,
    repliesLabel,
    textLabel,
  } from "./labels";
  import { provideNames, useNames, withNodes } from "./mentions";
  import MessageIcon from "./MessageIcon.svelte";
  import MessageList from "./MessageList.svelte";
  import type { DeletedCopyTarget } from "./thread";
  import { createThreadStore } from "./thread-store.svelte";
  import type { SearchBridge } from "./thread-store-types";
  import { provideThreadView } from "./thread-view.svelte";
  import ThreadTopStrips from "./ThreadTopStrips.svelte";

  let {
    conversationId,
    snapshot,
    messageRevision = 0,
    deletedRevision = 0,
    canSend,
    isAdmin,
    canTurnOn,
    place,
    readers = $bindable(),
    scrollTops,
    searchBridge,
    drafts = $bindable(),
    reactions = $bindable(),
    onchanged,
    onclear,
    ondeleted,
    onexpired,
  }: {
    conversationId: string;
    snapshot: Snapshot | null;
    messageRevision?: number;
    deletedRevision?: number;
    canSend: boolean;
    isAdmin: boolean;
    /** This person can end the pause of all sending. */
    canTurnOn: boolean;
    /** The network and the radio of this conversation, or nothing with only one. */
    place: string;
    /** Who can read this conversation, for the heading of the page. */
    readers: string;
    scrollTops?: Record<string, number>;
    searchBridge?: SearchBridge;
    drafts: MessageDrafts;
    reactions: Record<string, SendAttempt>;
    onchanged: (conversation: Conversation) => void;
    onclear?: (target: DeletedCopyTarget) => void;
    /** The list shows the newest text, so it has to be read again. */
    ondeleted: (target: DeletedCopyTarget) => void;
    onexpired: () => void;
  } = $props();

  const id = $props.id();
  const own = untrack(() => conversationId);
  const view = provideThreadView();
  const clock = createMinuteClock();
  const store = createThreadStore({
    conversationId: own,
    canSend: () => canSend,
    reactions: () => reactions,
    scrollTops: () => scrollTops ?? {},
    onchanged: (next) => onchanged(next),
    ondeleted: (target) => ondeleted(target),
    onexpired: () => onexpired(),
  });

  const pageNames = useNames();
  /** The sender of a loaded message can be missing on the map. */
  const names = $derived(
    withNodes(
      pageNames(store.conversation?.network_id),
      store.shown.map((message) => message.sender),
    ),
  );
  provideNames(() => names);

  let sending = $state(false);
  let asking = $state<"store" | "delete" | null>(null);
  let removing = $state.raw<MessageReaction | null>(null);
  let removePending = $state(false);
  let removeError = $state("");
  let removeKey = "";
  let region = $state<HTMLDivElement>();
  let disposed = false;

  let initialized = false;
  $effect(() => {
    void canSend;
    untrack(() => {
      if (!initialized) {
        initialized = true;
        store.reload();
      } else {
        store.refreshSenders(true);
      }
    });
  });
  $effect(() => {
    if (!isAdmin) removing = asking = null;
  });
  const messageChanges = createMessageChangeTracker(
    untrack(() => messageRevision),
  );
  let seenDeleted = untrack(() => deletedRevision);
  $effect(() => {
    if (deletedRevision !== seenDeleted) {
      seenDeleted = deletedRevision;
      untrack(() => store.reload(true));
    }
  });
  /** Messages without text that the other places were told about. */
  const told: Record<string, string> = {};
  $effect(() => {
    const shown = store.shown;
    untrack(() => {
      for (const item of shown) {
        if (
          item.text === null &&
          item.text_state !== "stored" &&
          told[item.id] !== item.text_state
        ) {
          told[item.id] = item.text_state;
          onclear?.({
            kind: "message",
            id: item.id,
            textState: item.text_state,
            conversationId: own,
            sequence: item.sequence,
          });
        }
      }
    });
  });
  $effect(() => {
    if (messageChanges.check(snapshot?.messages_cursor, messageRevision))
      untrack(() => store.refreshBackground());
  });
  const sendersKey = $derived.by(() => {
    if (!snapshot || !store.conversation) return null;
    const networkId = store.conversation.network_id;
    const sources = snapshot.sources
      .filter(
        (source) =>
          source.protocol === "meshtastic" &&
          (!source.network_id || source.network_id === networkId),
      )
      .map((source) =>
        [
          source.id,
          source.state,
          source.network_id ?? "",
          source.capabilities.join(","),
        ].join(":"),
      )
      .sort()
      .join("|");
    return `${snapshot.messages_cursor ?? ""}|${snapshot.transmissions_paused ?? ""}|${sources}`;
  });
  let lastSendersKey: string | null | undefined;
  $effect(() => {
    const next = sendersKey;
    if (next === null) return;
    const changed = lastSendersKey !== undefined && next !== lastSendersKey;
    lastSendersKey = next;
    if (changed) untrack(() => store.refreshSenders());
  });
  $effect(() => {
    void store.state;
    void store.atEnd;
    void store.endVisible;
    untrack(() => store.markRead());
  });
  onMount(() => {
    return () => {
      disposed = true;
      clock.dispose();
      store.dispose();
    };
  });

  const current = $derived.by<MessageDraft>(() => {
    const value = drafts[own] ?? emptyDraft();
    const radios = store.senders?.senders ?? [];
    if (value.attempt) return value;
    const sourceId = radios.some((item) => item.source_id === value.sourceId)
      ? value.sourceId
      : ((radios.find((item) => item.ready) ?? radios[0])?.source_id ?? "");
    return { ...value, sourceId };
  });
  const radio = $derived(
    store.senders?.senders.find((item) => item.source_id === current.sourceId),
  );
  const overMqtt = $derived(Boolean(radio?.over_mqtt));
  $effect(() => {
    readers = store.conversation
      ? `${readersLine(store.conversation, overMqtt)} ${place}`
      : "";
  });
  const replies = $derived(
    store.conversation ? repliesLabel(store.conversation) : "",
  );
  const readDraft = (): MessageDraft =>
    disposed ? (drafts[own] ?? emptyDraft()) : current;
  const canAct = $derived(
    canSend && Boolean(radio?.ready) && !store.senders?.paused,
  );
  const mentions = $derived.by<MentionCandidate[]>(() => {
    const seen: Record<string, true> = {};
    const list: MentionCandidate[] = [];
    const add = (id: string, name: string, detail?: string): void => {
      const trimmed = name.trim();
      if (!trimmed || seen[id]) return;
      seen[id] = true;
      list.push({ id, name: trimmed, detail });
    };
    for (const message of store.shown) {
      if (!message.outgoing) add(message.sender.id, nodeName(message.sender));
    }
    for (const node of store.conversation?.nodes ?? []) {
      if (!node.own) add(node.id, nodeName(node));
    }
    const ownIds: Record<string, true> = {};
    for (const node of store.conversation?.nodes ?? []) {
      if (node.own) ownIds[node.id] = true;
    }
    for (const node of snapshot?.nodes ?? []) {
      if (
        node.protocol === "meshtastic" &&
        node.network_id === store.conversation?.network_id &&
        !ownIds[node.id]
      ) {
        add(node.id, node.name || node.native_id || "");
      }
    }
    return list;
  });

  function startReply(message: Message): void {
    if (sending) return;
    drafts[own] = {
      ...current,
      attempt: null,
      replyTo: {
        id: message.id,
        name: nodeName(message.sender),
        snippet: message.text ?? textLabel(message),
        textState: message.text_state,
      },
    };
    document.getElementById(`${id}-text`)?.focus();
  }

  function startRetry(
    message: MessageReaction,
    mode: "safe" | "duplicate",
  ): void {
    if (sending || message.text === null) return;
    const full = store.byId.get(message.id);
    const parent = full?.reply_preview
      ? {
          id: full.reply_preview.id,
          name: nodeName(full.reply_preview.sender),
          snippet: full.reply_preview.text ?? textLabel(full.reply_preview),
          textState: full.reply_preview.text_state,
        }
      : null;
    drafts[own] = editDraft(current, {
      text: message.text,
      retryMode: mode,
      replyTo: parent,
    });
    store.setStatus("Loaded message into editor.");
    document.getElementById(`${id}-text`)?.focus();
  }

  setDeliveryContext({
    get kind() {
      return store.conversation?.kind ?? "channel";
    },
    get target() {
      return store.conversation
        ? conversationTitle(store.conversation)
        : "The other radio";
    },
    get canSend() {
      return canSend;
    },
    get now() {
      return clock.now;
    },
    radioName: (sourceId) =>
      store.senders?.senders.find((item) => item.source_id === sourceId)
        ?.name ??
      snapshot?.sources.find((item) => item.id === sourceId)?.name ??
      radio?.name ??
      "the radio",
    gatewayName: (nativeId) =>
      snapshot?.nodes.find((item) => item.native_id === nativeId)?.name ??
      undefined,
    onretry: startRetry,
  });

  function goToNewest(): void {
    region?.focus({ preventScroll: true });
    view.setChain(null);
    void store.follow();
  }

  async function remove(): Promise<void> {
    if (!isAdmin || !removing || removePending) return;
    const target = removing;
    removePending = true;
    removeError = "";
    try {
      await store.deleteMessage(target, removeKey);
      removing = null;
    } catch (failure) {
      if (isPermissionDenied(failure)) removing = null;
      else removeError = store.fail(failure);
    } finally {
      removePending = false;
    }
  }
</script>

<svelte:document onvisibilitychange={() => store.markRead()} />

{#if store.missing}
  <Notice title="This conversation does not exist">
    It may have expired. Select another conversation from the list.
  </Notice>
{:else}
  {#if store.error}<p class="field-error" role="alert">{store.error}</p>
    <Button onclick={() => store.reload()}>Reload messages</Button>{/if}
  {#if !store.state || !store.conversation}
    {#if !store.error}<p class="action-status" role="status">
        Loading messages…
      </p>{/if}
  {:else}
    {#if !store.conversation.stores_text}
      <Notice title="New messages appear without their text">
        {#if store.conversation.kind === "direct"}
          An administrator chose not to save direct messages.
        {:else if isAdmin}
          <p>Saving is off for this channel.</p>
          <Button onclick={() => (asking = "store")}>Save new messages</Button>
        {:else}
          An administrator can choose to save the messages of this channel.
        {/if}
      </Notice>
    {/if}
    <ThreadTopStrips {store} {searchBridge} />
    <MessageList
      {store}
      listId={`${id}-list`}
      now={clock.now}
      context={{
        canAct,
        canDelete: isAdmin,
        sending,
        radioName: radio?.name ?? "",
        overMqtt,
        onreply: startReply,
        onreact: async (message, emoji) => {
          let ok = false;
          await keepFocus(async () => {
            ok = await store.react(message, emoji, current.sourceId);
          }, [() => region]);
          return ok;
        },
        oncancel: async (commandId) => {
          let ok = false;
          await keepFocus(async () => {
            ok = await store.cancel(commandId);
          }, [() => region]);
          return ok;
        },
        ondelete: (target) => {
          removeKey = crypto.randomUUID();
          removeError = "";
          removing = target;
        },
      }}
      highlightTerms={searchBridge?.highlightTerms ?? []}
      selectedMatchId={searchBridge?.selectedMessageId ?? null}
      bind:region
    />
    <div class="page-column messages-below">
      {#if replies}
        <Button
          variant="primary"
          class="messages-replies"
          onclick={() => {
            // A target outside the shown exchange would stay hidden.
            view.setChain(null);
            void store.showReply();
          }}
        >
          <MessageIcon name="reply" />{replies}<MessageIcon name="down" />
        </Button>
      {/if}
      {#if searchBridge?.active && store.state?.after}
        <div class="messages-catchup">
          <span class="metadata">
            Showing messages before and after this match.
          </span>
          <Button variant="secondary" onclick={goToNewest}>
            Jump to newest
          </Button>
        </div>
      {:else if store.conversation.unread > 0}
        <div class="messages-catchup">
          <span class="metadata">
            {store.conversation.unread >= 100
              ? "100+ unread messages"
              : pluralize(
                  store.conversation.unread,
                  "unread message",
                  "unread messages",
                )}
          </span>
          <div class="messages-catchup-actions">
            <Button
              variant="quiet"
              onclick={() => {
                void store.markConversationRead();
                document.getElementById(`${id}-text`)?.focus();
              }}
            >
              Mark read
            </Button>
            {#if !store.atEnd || store.state?.after}
              <Button variant="secondary" onclick={goToNewest}>
                Go to newest
              </Button>
            {/if}
          </div>
        </div>
      {:else if !store.atEnd || store.state?.after}
        <div class="messages-catchup">
          <Button onclick={goToNewest}>
            {store.waiting
              ? `Go to ${pluralize(store.waiting, "new message", "new messages")}`
              : "Go to newest"}
          </Button>
        </div>
      {/if}
      <p class="action-status" role="status">{store.status}</p>
      {#if canSend && store.senders?.paused}<SendingPaused
          {canTurnOn}
          focusAfter={elementById(`${id}-text`)}
          onchanged={() => store.reload()}
          onturnon={() => turnOnSending(onexpired)}
        />{/if}
      <Composer
        textId={`${id}-text`}
        conversation={store.conversation}
        senders={store.senders}
        {canSend}
        {mentions}
        bind:pending={sending}
        bind:draft={
          readDraft,
          (next) => {
            drafts[own] = next;
          }
        }
        onsend={(text, replyTo, tapback, attempt) => {
          // A message outside the shown chain would be hidden from the person who sent it.
          if (!view.visible(store.shown).some((item) => item.id === replyTo))
            view.setChain(null);
          return store.send(text, replyTo, tapback, attempt);
        }}
        onerror={(failure) => {
          store.reload();
          return store.fail(failure);
        }}
        onjump={(messageId) => void store.jumpTo(messageId)}
      />
      {#if isAdmin}
        <ConversationStorage
          conversation={store.conversation}
          bind:asking
          onchanged={(next) => {
            if (next) {
              store.setConversation(next);
              onchanged(next);
            } else ondeleted({ kind: "conversation", conversationId: own });
            store.reload(next === null);
          }}
          onfailed={store.fail}
        />
      {/if}
    </div>
  {/if}
{/if}
<ConfirmDialog
  open={isAdmin && removing !== null}
  title="Delete this message?"
  description="Its text is deleted for everyone who uses BunnyUI, and stays deleted if a copy arrives later. The sender, the time, and the reception details stay. The radios that received the message keep it."
  action="Delete message text"
  pendingLabel="Deleting…"
  pending={removePending}
  error={removeError}
  focusFallback={() => region}
  onconfirm={() => void remove()}
  oncancel={() => {
    removing = null;
  }}
>
  <p>Backups that already exist keep the text until they expire.</p>
</ConfirmDialog>
