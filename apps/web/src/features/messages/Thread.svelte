<script lang="ts">
  import { onMount, tick, untrack } from "svelte";
  import {
    ApiError,
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
    mayHaveArrived,
  } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import {
    type Conversation,
    type Message,
    type MessagePage,
    messagesApi,
    type MessageSenders,
  } from "../../shared/messages-api";
  import {
    CoalescedRefresh,
    LIVE_BACKGROUND_DELAY,
    onRefreshRequested,
  } from "../../shared/pending-refresh";
  import { pluralize } from "../../shared/format";
  import type { Snapshot } from "../../shared/types";
  import { turnOnSending } from "../../shared/sending";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Notice from "../../ui/Notice.svelte";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import Composer from "./Composer.svelte";
  import ConversationStorage from "./ConversationStorage.svelte";
  import MessageItem from "./MessageItem.svelte";
  import {
    emptyDraft,
    type MessageDraft,
    type MessageDrafts,
    newAttempt,
    type SendAttempt,
  } from "./draft";
  import { nodeName, readersLine, textLabel } from "./labels";
  import {
    arrange,
    fromPages,
    isNew,
    lastSequence,
    reaches,
    type ThreadState,
    withEarlier,
    withMessage,
    withRead,
  } from "./thread";

  let {
    conversationId,
    snapshot,
    canSend,
    isAdmin,
    canCancel,
    canTurnOn,
    place,
    drafts = $bindable(),
    reactions = $bindable(),
    onchanged,
    ondeleted,
    onexpired,
  }: {
    conversationId: string;
    snapshot: Snapshot | null;
    canSend: boolean;
    isAdmin: boolean;
    canCancel: boolean;
    /** This person can end the pause of all sending. */
    canTurnOn: boolean;
    /** The network and the radio of this conversation, or nothing with only one. */
    place: string;
    drafts: MessageDrafts;
    reactions: Record<string, SendAttempt>;
    onchanged: (conversation: Conversation) => void;
    /** The list shows the newest text, so it has to be read again. */
    ondeleted: () => void;
    onexpired: () => void;
  } = $props();

  const id = $props.id();
  // An answer can arrive after the person opened another conversation.
  const own = untrack(() => conversationId);
  /** A reader this close to the end follows new messages. */
  const END_DISTANCE = 96;
  /** After a key, the wheel, or a finger moved the list, nothing pulls it back this long. */
  const MOVING_MS = 500;
  let conversation = $state.raw<Conversation | null>(null);
  let thread = $state.raw<ThreadState | null>(null);
  let senders = $state.raw<MessageSenders | null>(null);
  let missing = $state(false);
  let error = $state("");
  let status = $state("");
  let earlier = $state(false);
  /** How many pages the person asked for. */
  let depth = 1;
  /** A reaction or a cancellation is on its way. */
  let busy = $state(false);
  let sending = $state(false);
  let asking = $state<"store" | "delete" | null>(null);
  let removing = $state.raw<Message | null>(null);
  let removePending = $state(false);
  let removeError = $state("");
  let removeKey = "";
  let region = $state<HTMLDivElement>();
  let below = $state<HTMLDivElement>();
  let atEnd = $state(true);
  let endMarker = $state<HTMLSpanElement>();
  let endVisible = $state(false);
  $effect(() => {
    if (!endMarker) return;
    const visibility = new IntersectionObserver(([entry]) => {
      endVisible = Boolean(entry?.isIntersecting);
    });
    visibility.observe(endMarker);
    return () => {
      visibility.disconnect();
      endVisible = false;
    };
  });
  let movedAt = -MOVING_MS;
  /** Where the person had read when this conversation opened. */
  let readBefore = $state<number | null>(null);
  let reading = 0;
  let disposed = false;
  const view = $derived(arrange(thread?.messages ?? []));
  const firstNew = $derived(
    readBefore === null
      ? undefined
      : view.shown.find((message) => isNew(message, readBefore ?? 0))?.id,
  );
  /** What arrived below the place that the person reads. */
  const waiting = $derived(
    atEnd
      ? 0
      : view.shown.filter((message) =>
          isNew(message, conversation?.read_sequence ?? 0),
        ).length,
  );
  const byId = $derived(
    new Map((thread?.messages ?? []).map((message) => [message.id, message])),
  );

  function fail(failure: unknown): string {
    if (isUnauthorized(failure)) onexpired();
    return isUnauthorized(failure) || isPermissionDenied(failure)
      ? ""
      : errorMessage(failure);
  }

  /** Keep the end in view, unless the person is moving away from it right now. */
  function stay(): void {
    if (!region) return;
    if (performance.now() - movedAt < MOVING_MS) scrolled();
    else region.scrollTop = region.scrollHeight;
  }

  async function follow(): Promise<void> {
    await tick();
    atEnd = true;
    fit();
    if (region) region.scrollTop = region.scrollHeight;
  }

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      try {
        let [page, radios] = await Promise.all([
          messagesApi.page(own, null, signal),
          canSend
            ? messagesApi.senders(own, signal).catch((failure) => {
                if (isPermissionDenied(failure)) return null;
                throw failure;
              })
            : null,
        ]);
        const newest = page.conversation;
        const messages = [...page.messages];
        // Someone else can delete the text of an earlier message, so every page on
        // the screen is read again. At the end, only the pages that were asked for.
        for (
          let pages = 1;
          page.next_before &&
          (atEnd ? pages < depth : !reaches(messages, thread));
          pages += 1
        ) {
          page = await messagesApi.page(own, page.next_before, signal);
          messages.push(...page.messages);
        }
        if (signal.aborted) return;
        const next = fromPages(
          messages,
          page.next_before,
          atEnd ? null : thread,
        );
        const first = thread === null;
        if (first && newest.unread) readBefore = newest.read_sequence;
        // This read can be older than the last read position.
        const known = withRead(
          newest,
          conversation?.read_sequence ?? 0,
          next.messages,
        );
        // A full page can keep its height: the oldest message goes as a new one comes.
        const arrived =
          lastSequence(next.messages) !== lastSequence(thread?.messages ?? []);
        const height = region?.scrollHeight;
        await keepFocus(() => {
          thread = next;
          conversation = known;
          senders = radios;
          missing = false;
          error = "";
        }, [() => region]);
        onchanged(known);
        await tick();
        if (first) await follow();
        else if (atEnd && (arrived || region?.scrollHeight !== height)) stay();
      } catch (failure) {
        if (signal.aborted) return;
        if (failure instanceof ApiError && failure.status === 404) {
          missing = true;
          thread = null;
        } else error = fail(failure);
      }
    },
  });

  $effect(() => {
    if (!canSend) senders = null;
    untrack(() => refresh.requestPriority("all"));
  });
  $effect(() => {
    if (!isAdmin) removing = asking = null;
  });
  onMount(() => {
    // A read that failed because the session expired runs again after sign-in.
    const stopRequests = onRefreshRequested(() => reload());
    return () => {
      disposed = true;
      stopRequests();
      refresh.dispose();
    };
  });
  $effect(() => {
    if (snapshot)
      untrack(() => {
        if (thread) refresh.requestBackground("all");
      });
  });

  /** Read again. After a deletion, nothing that was shown may stay. */
  function reload(deleted = false): void {
    if (deleted && thread) thread = { messages: [], before: null };
    refresh.requestPriority("all");
  }

  /** A message counts as read when its end was on a visible screen. */
  function markRead(): void {
    if (
      !conversation ||
      !thread ||
      !atEnd ||
      !endVisible ||
      !endMarker?.getClientRects().length ||
      endMarker.closest("[inert]") ||
      document.visibilityState !== "visible"
    )
      return;
    const sequence = lastSequence(thread.messages);
    if (sequence <= Math.max(conversation.read_sequence, reading)) return;
    reading = sequence;
    void messagesApi.read(own, sequence).then(
      (position) => {
        if (disposed || !conversation) return;
        conversation = withRead(
          conversation,
          position.sequence,
          thread?.messages ?? [],
        );
        onchanged(conversation);
      },
      () => {
        // The next refresh tries again.
        if (reading === sequence) reading = 0;
      },
    );
  }
  $effect(() => {
    void thread;
    void atEnd;
    void endVisible;
    untrack(markRead);
  });

  /** The list gets what the rest of the page leaves, so its end and the field stay in view. */
  function fit(): void {
    const panel = region?.closest(".app-panel-content");
    const frame = panel?.closest(".app-panel");
    const workspace = frame?.closest(".app-shell");
    if (!region || !below || !panel || !frame || !workspace) return;
    const body = panel.getBoundingClientRect();
    const style = getComputedStyle(frame);
    // On desktop the panel can shrink to its contents. Use its available height
    // so adding a composer line gives up history space instead of moving the field.
    const capacity =
      style.maxBlockSize === "none"
        ? body.height
        : workspace.clientHeight -
          2 * Number.parseFloat(style.insetBlockStart) -
          (frame.getBoundingClientRect().height - body.height);
    const list = region.getBoundingClientRect();
    const above = list.top - body.top + panel.scrollTop;
    const gap = below.getBoundingClientRect().top - list.bottom;
    const padding = Number.parseFloat(getComputedStyle(panel).paddingBlockEnd);
    const room = capacity - above - gap - below.offsetHeight - padding;
    const size = `${room}px`;
    if (region.style.getPropertyValue("--messages-room") === size) return;
    region.style.setProperty("--messages-room", size);
    if (atEnd) stay();
  }

  // Before the browser paints, a field that grew takes its height from the list.
  $effect(() => {
    const panel = region?.closest(".app-panel-content");
    const workspace = panel?.closest(".app-shell");
    if (!below || !panel || !workspace) return;
    const sizes = new ResizeObserver(() => untrack(fit));
    sizes.observe(below);
    sizes.observe(panel);
    sizes.observe(workspace);
    return () => {
      sizes.disconnect();
    };
  });
  $effect(() => {
    const list = region;
    const moved = (): void => {
      movedAt = performance.now();
    };
    const kinds = ["keydown", "wheel", "touchmove"] as const;
    for (const kind of kinds)
      list?.addEventListener(kind, moved, { passive: true });
    return () => {
      for (const kind of kinds) list?.removeEventListener(kind, moved);
    };
  });
  // A notice above the list comes and goes.
  $effect(() => {
    void [conversation?.stores_text, error];
    untrack(fit);
  });

  function scrolled(): void {
    if (region)
      atEnd =
        region.scrollHeight - region.scrollTop - region.clientHeight <
        END_DISTANCE;
  }

  async function loadEarlier(): Promise<void> {
    if (earlier || !thread?.before) return;
    earlier = true;
    try {
      let shown: ThreadState | null;
      let page: MessagePage;
      // An answer fits only the list that it was requested for. Another list can
      // start at another message, or can have lost text that the answer still has.
      do {
        shown = thread;
        if (!shown?.before) return;
        page = await messagesApi.page(own, shown.before);
        if (disposed) return;
      } while (thread !== shown);
      const height = region?.scrollHeight ?? 0;
      const top = region?.scrollTop ?? 0;
      thread = withEarlier(shown, page);
      depth += 1;
      error = "";
      await tick();
      // The message that was in view stays where it was.
      if (region) region.scrollTop = top + region.scrollHeight - height;
    } catch (failure) {
      if (!disposed) error = fail(failure);
    } finally {
      earlier = false;
    }
  }

  function sent(message: Message): void {
    if (disposed || !thread) return;
    thread = withMessage(thread, message);
    void follow();
    // A read that began before this message must not take it away again.
    refresh.requestPriority("all");
  }

  async function send(
    text: string,
    replyTo: string | null,
    tapback: boolean,
    attempt: SendAttempt,
  ): Promise<void> {
    sent(
      await messagesApi.send(
        own,
        {
          source_id: attempt.sourceId,
          text,
          reply_to: replyTo,
          tapback,
          epoch: attempt.epoch,
        },
        attempt.key,
      ),
    );
  }

  const current = $derived.by<MessageDraft>(() => {
    const value = drafts[own] ?? emptyDraft();
    const radios = senders?.senders ?? [];
    if (value.attempt) return value;
    // A fresh draft can use a different radio if its original radio was removed.
    const sourceId = radios.some((item) => item.source_id === value.sourceId)
      ? value.sourceId
      : ((radios.find((item) => item.ready) ?? radios[0])?.source_id ?? "");
    return { ...value, sourceId };
  });
  /** The radio that would send also passes this channel on to its MQTT server. */
  const overMqtt = $derived(
    senders?.senders.find(({ source_id }) => source_id === current.sourceId)
      ?.over_mqtt,
  );
  // After navigation, a late send must compare its key with the shared draft.
  const readDraft = (): MessageDraft =>
    disposed ? (drafts[own] ?? emptyDraft()) : current;
  const radio = $derived(
    senders?.senders.find((item) => item.source_id === current.sourceId),
  );
  const canAct = $derived(canSend && Boolean(radio?.ready) && !senders?.paused);

  async function react(message: Message, emoji: string): Promise<void> {
    if (busy || !senders) return;
    busy = true;
    status = "";
    const action = JSON.stringify([own, message.id, emoji]);
    const attempt =
      reactions[action] ?? newAttempt(current.sourceId, senders.epoch);
    reactions[action] = attempt;
    try {
      await send(emoji, message.id, true, attempt);
      if (reactions[action]?.key === attempt.key) delete reactions[action];
      status = `Reaction ${emoji} queued.`;
    } catch (failure) {
      if (!mayHaveArrived(failure) && reactions[action]?.key === attempt.key)
        delete reactions[action];
      status = fail(failure);
    } finally {
      busy = false;
    }
  }

  async function cancel(commandId: string): Promise<void> {
    if (busy) return;
    busy = true;
    status = "";
    try {
      await messagesApi.cancel(commandId, crypto.randomUUID());
      status = "Message canceled.";
    } catch (failure) {
      status = fail(failure);
    } finally {
      busy = false;
    }
    refresh.requestPriority("all");
  }

  async function remove(): Promise<void> {
    if (!isAdmin || !removing || removePending) return;
    const target = removing;
    removePending = true;
    removeError = "";
    try {
      await messagesApi.deleteMessage(target.id, removeKey);
      if (thread)
        thread = withMessage(thread, {
          ...target,
          text: null,
          text_state: "deleted",
        });
      removing = null;
      status = "Message text deleted.";
      ondeleted();
      refresh.requestPriority("all");
    } catch (failure) {
      if (isPermissionDenied(failure)) removing = null;
      else removeError = fail(failure);
    } finally {
      removePending = false;
    }
  }
</script>

<svelte:document onvisibilitychange={markRead} />

{#if missing}
  <Notice title="This conversation does not exist">
    It may have expired. Select another conversation from the list.
  </Notice>
{:else}
  {#if error}<p class="field-error" role="alert">{error}</p>
    <Button onclick={() => refresh.requestPriority("all")}>
      Reload messages
    </Button>{/if}
  {#if !thread || !conversation}
    {#if !error}<p class="action-status" role="status">
        Loading messages…
      </p>{/if}
  {:else}
    <p class="lede messages-readers">
      {readersLine(conversation, overMqtt)}
      {place}
    </p>
    {#if !conversation.stores_text}
      <Notice title="New messages appear without their text">
        {#if conversation.kind === "direct"}
          An administrator chose not to save direct messages.
        {:else if isAdmin}
          <p>
            BunnyUI does not save what people write here unless you turn that
            on.
          </p>
          <Button onclick={() => (asking = "store")}>
            Save messages for 30 days
          </Button>
        {:else}
          An administrator can choose to save the messages of this channel.
        {/if}
      </Notice>
    {/if}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex (a scroll region needs the keyboard) -->
    <div
      class="messages-scroll"
      role="region"
      aria-labelledby={`${id}-list`}
      tabindex="0"
      bind:this={region}
      onscroll={scrolled}
    >
      <h2 id={`${id}-list`} class="sr-only">Message history</h2>
      {#if thread.before}<Button
          pending={earlier}
          onclick={() => void keepFocus(loadEarlier, [() => region])}
        >
          {earlier ? "Loading earlier messages…" : "Earlier messages"}
        </Button>{/if}
      {#if view.shown.length}
        <ol class="messages-items">
          {#each view.shown as message (message.id)}
            {#if message.id === firstNew}<li class="messages-new">
                New messages
              </li>{/if}
            <MessageItem
              {message}
              answered={message.reply_to
                ? byId.get(message.reply_to)
                : undefined}
              tapbacks={view.tapbacks.get(message.id) ?? []}
              {canAct}
              {canCancel}
              canDelete={isAdmin}
              {busy}
              {sending}
              onreply={() => {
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
              }}
              onreact={(emoji) =>
                void keepFocus(() => react(message, emoji), [() => region])}
              oncancel={(commandId) =>
                void keepFocus(() => cancel(commandId), [() => region])}
              ondelete={(target) => {
                removeKey = crypto.randomUUID();
                removeError = "";
                removing = target;
              }}
            />
          {/each}
        </ol>
        <span class="messages-end" bind:this={endMarker} aria-hidden="true"
        ></span>
      {:else}
        <p class="metadata">No messages in this conversation yet.</p>
      {/if}
    </div>
    <div class="page-column" bind:this={below}>
      {#if !atEnd}<Button
          onclick={() => {
            region?.focus({ preventScroll: true });
            void follow();
          }}
        >
          {waiting
            ? `Go to ${pluralize(waiting, "new message", "new messages")}`
            : "Go to the newest message"}
        </Button>{/if}
      <p class="action-status" role="status">{status}</p>
      {#if canSend && senders?.paused}<SendingPaused
          {canTurnOn}
          focusAfter={elementById(`${id}-text`)}
          onchanged={() => refresh.requestPriority("all")}
          onturnon={() => turnOnSending(onexpired)}
        />{/if}
      <Composer
        textId={`${id}-text`}
        {conversation}
        {senders}
        {canSend}
        bind:pending={sending}
        bind:draft={
          readDraft,
          (next) => {
            drafts[own] = next;
          }
        }
        onsend={send}
        onerror={(failure) => {
          refresh.requestPriority("all");
          return fail(failure);
        }}
      />
      {#if isAdmin}
        <ConversationStorage
          {conversation}
          bind:asking
          onchanged={(next) => {
            if (next) {
              conversation = next;
              onchanged(next);
            } else ondeleted();
            reload(next === null);
          }}
          onfailed={fail}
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
