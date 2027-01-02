<script lang="ts">
  import { untrack } from "svelte";
  import {
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
  } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { createMessageChangeTracker } from "../../shared/message-change";
  import {
    type Conversation,
    type ConversationList as Conversations,
    messagesApi,
  } from "../../shared/messages-api";
  import {
    CoalescedRefresh,
    LIVE_BACKGROUND_DELAY,
    onRefreshRequested,
  } from "../../shared/pending-refresh";
  import type { Snapshot } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import { createMinuteClock } from "./clock.svelte";
  import ConversationList from "./ConversationList.svelte";
  import DecodingPanel from "./DecodingPanel.svelte";
  import MessageIcon from "./MessageIcon.svelte";
  import NewConversation from "./NewConversation.svelte";
  import SearchPane from "./SearchPane.svelte";
  import StorageSettings from "./StorageSettings.svelte";
  import PanelResize from "./PanelResize.svelte";
  import Thread from "./Thread.svelte";
  import { ensureMessageSession, type MessageSessionHolder } from "./session";
  import { createSearchBridge } from "./search-bridge.svelte";
  import { conversationTitle, nodeName } from "./labels";
  import { namesByNetwork, provideNames } from "./mentions";
  import {
    applyMarkAllRead,
    MAX_UNREAD,
    clearDeletedCopies,
    type DeletedCopyTarget,
    preserveRead,
    sortConversations,
  } from "./thread";

  let {
    conversationId,
    snapshot,
    messageRevision = 0,
    permissions,
    session,
    onunread,
    onnavigate,
    onvisit,
    onrecheck,
    onexpired,
  }: {
    /** The conversation in the address, or null for the list alone. */
    conversationId: string | null;
    snapshot: Snapshot | null;
    messageRevision?: number;
    permissions: readonly string[];
    session: MessageSessionHolder;
    onunread?: (total: number) => void;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string, moveFocus?: boolean) => void;
    /** Asks the server for the permissions again. */
    onrecheck: () => void;
    onexpired: () => void;
  } = $props();

  const messageState = untrack(() => ensureMessageSession(session));
  const clock = createMinuteClock();
  const now = $derived(new Date(clock.now));

  let list = $state.raw<Conversations | null>(null);
  // A deep link can confirm a read before the initial list arrives.
  let beforeList: Conversation | undefined;
  let error = $state("");
  let listStatus = $state("");
  let markingAll = $state(false);
  /** The next list says whether everything is read. */
  let markedAll = false;
  let loadingMore = $state(false);
  let deletedRevision = $state(0);
  /** Who can read the open conversation. */
  let readers = $state("");
  const canRead = $derived(permissions.includes("messages:read"));
  const canSend = $derived(permissions.includes("messages:send"));
  const isAdmin = $derived(permissions.includes("admin"));
  const selected = $derived(
    list?.conversations.find((item) => item.id === conversationId),
  );
  const names = $derived(namesByNetwork(snapshot, list?.conversations ?? []));
  provideNames((networkId = "") => names.get(networkId));
  const title = $derived(
    selected ? conversationTitle(selected) : "Conversation",
  );
  const searchBridge = createSearchBridge({
    session: messageState,
    conversationId: () => conversationId,
    snapshot: () => snapshot,
    messageRevision: () => messageRevision,
    onvisit: (path, moveFocus) => onvisit(path, moveFocus),
    onexpired: () => onexpired(),
  });
  const nextUnread = $derived.by(() => {
    const items = list?.conversations ?? [];
    const unread = items.filter(
      (item) => item.id !== conversationId && item.unread > 0,
    );
    if (!unread.length) return null;
    const forYou = unread.find(
      (item) => item.peer_wrote_last || item.replies_to_you.count > 0,
    );
    if (forYou) return forYou;
    const currentIndex = items.findIndex((item) => item.id === conversationId);
    const after =
      currentIndex >= 0
        ? items.slice(currentIndex + 1).find((item) => item.unread > 0)
        : undefined;
    return after ?? unread[0] ?? null;
  });

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      try {
        const next = await messagesApi.conversations(undefined, signal);
        if (signal.aborted || !canRead) return;
        await keepFocus(() => {
          const previous =
            list?.conversations ?? (beforeList ? [beforeList] : []);
          const known = new Map(previous.map((item) => [item.id, item]));
          beforeList = undefined;
          list = {
            ...next,
            conversations: next.conversations.map((item) =>
              preserveRead(item, known.get(item.id)),
            ),
          };
          onunread?.(next.unread_total);
          error = "";
          if (markedAll)
            listStatus = next.unread_total
              ? "Marked as read. Newer messages arrived meanwhile."
              : "All conversations marked as read.";
          markedAll = false;
        }, [elementById("page-heading")]);
      } catch (failure) {
        if (signal.aborted || !canRead) return;
        if (isUnauthorized(failure)) onexpired();
        else if (!isPermissionDenied(failure)) error = errorMessage(failure);
      }
    },
  });

  $effect(() => {
    if (canRead) untrack(() => refresh.requestPriority("all"));
    // Text that was read with a permission must not outlive it.
    else {
      refresh.reset();
      list = null;
      beforeList = undefined;
      error = "";
      onunread?.(0);
      searchBridge.clear();
    }
  });
  const messageChanges = createMessageChangeTracker(
    untrack(() => messageRevision),
  );
  $effect(() => {
    const changed = messageChanges.check(
      snapshot?.messages_cursor,
      messageRevision,
    );
    if (canRead && changed)
      untrack(() => {
        if (list) refresh.requestBackground("all");
      });
  });
  $effect(() => {
    // A read that failed because the session expired runs again after sign-in.
    const stopRequests = onRefreshRequested(() => {
      if (canRead) refresh.requestPriority("all");
    });
    return () => {
      stopRequests();
      refresh.dispose();
    };
  });

  function accept(next: Conversation): void {
    if (!canRead) return;
    if (!list) {
      beforeList = next;
      return;
    }
    const previous = list.conversations.find((item) => item.id === next.id);
    const merged = previous ? preserveRead(next, previous) : next;
    const delta = previous ? merged.unread - previous.unread : merged.unread;
    const unreadTotal = Math.max(0, list.unread_total + delta);
    const updated = previous
      ? list.conversations.map((item) => (item.id === next.id ? merged : item))
      : [merged, ...list.conversations];
    const conversations =
      previous && merged.latest_at === previous.latest_at
        ? updated
        : sortConversations(updated);
    list = {
      ...list,
      unread_total: unreadTotal,
      conversations,
    };
    onunread?.(unreadTotal);
    // A count at its limit does not say how many messages were read.
    if (previous && previous.unread >= MAX_UNREAD && delta < 0)
      refresh.requestBackground("all");
  }

  function clearCopies(target: DeletedCopyTarget): void {
    const cleared = clearDeletedCopies(
      {
        drafts: messageState.drafts,
        conversations: list?.conversations,
      },
      target,
    );
    if (cleared.drafts && cleared.drafts !== messageState.drafts) {
      for (const [id, draft] of Object.entries(cleared.drafts)) {
        if (messageState.drafts[id] !== draft) messageState.drafts[id] = draft;
      }
    }
    if (
      list &&
      cleared.conversations &&
      cleared.conversations !== list.conversations
    ) {
      list = { ...list, conversations: [...cleared.conversations] };
    }
    searchBridge.clearCopies(target);
  }

  async function markAllRead(): Promise<void> {
    if (!canRead || !list || markingAll) return;
    markingAll = true;
    error = "";
    listStatus = "";
    const ceiling = list.max_sequence;
    try {
      await messagesApi.markAllRead({ up_to_sequence: ceiling });
      if (!canRead || !list) return;
      list = applyMarkAllRead(list, ceiling);
      onunread?.(list.unread_total);
      markedAll = true;
      (
        document.querySelector<HTMLElement>(
          "[data-filter][aria-pressed=true]",
        ) ?? elementById("page-heading")()
      )?.focus();
      refresh.requestPriority("all");
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else if (!isPermissionDenied(failure)) error = errorMessage(failure);
    } finally {
      markingAll = false;
    }
  }

  async function loadMore(): Promise<void> {
    if (!canRead || !list?.next_before || loadingMore) return;
    loadingMore = true;
    error = "";
    try {
      const next = await messagesApi.conversations({
        before: list.next_before,
      });
      if (!canRead || !list) return;
      const byId = new Map(list.conversations.map((item) => [item.id, item]));
      for (const item of next.conversations)
        byId.set(item.id, preserveRead(item, byId.get(item.id)));
      list = {
        ...list,
        conversations: sortConversations([...byId.values()]),
        next_before: next.next_before,
        truncated: next.truncated,
        unread_total: next.unread_total,
        max_sequence: Math.max(list.max_sequence, next.max_sequence),
      };
      onunread?.(next.unread_total);
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else if (!isPermissionDenied(failure)) error = errorMessage(failure);
    } finally {
      loadingMore = false;
    }
  }

  /** Which radio and network a conversation belongs to matters only with several. */
  const several = $derived(
    (list?.policies.length ?? 0) > 1 || (list?.radios.length ?? 0) > 1,
  );

  function networkName(id: string): string {
    return (
      list?.policies.find((policy) => policy.network_id === id)?.network_name ??
      "Unknown mesh"
    );
  }
</script>

{#if !canRead}
  <section class="panel">
    <h1 id="page-heading" tabindex="-1">Messages</h1>
    <AccessDenied {onrecheck}>
      This page needs an account that can read messages.
    </AccessDenied>
  </section>
{:else}
  <div
    class={[
      "page-parts",
      "messages-page",
      {
        "has-thread": conversationId !== null,
      },
    ]}
  >
    <section class="page-column messages-list" aria-label="Conversations">
      {#if messageState.search.open}
        <SearchPane
          conversations={list?.conversations ?? []}
          {now}
          {snapshot}
          activeConversation={selected ?? null}
          subHeading={conversationId !== null}
          {searchBridge}
        />
      {:else}
        <div class="messages-list-head">
          {#if conversationId === null}
            <h1 id="page-heading" tabindex="-1">Messages</h1>
          {:else}
            <h2 class="messages-pane-title">Messages</h2>
          {/if}
          <button
            id="messages-search-open"
            type="button"
            class="messages-icon-btn"
            aria-label="Search"
            data-tip="Search"
            onclick={() => searchBridge.openAll()}
          >
            <MessageIcon name="search" />
          </button>
        </div>
        {#if listStatus}<p class="action-status" role="status">
            {listStatus}
          </p>{/if}
        {#if error}<p class="field-error" role="alert">{error}</p>
          <Button onclick={() => refresh.requestPriority("all")}>
            Reload conversations
          </Button>{/if}
        {#if !list}
          {#if !error}<p class="action-status" role="status">
              Loading conversations…
            </p>{/if}
        {:else}
          {#if list.conversations.length}
            <ConversationList
              conversations={list.conversations}
              {now}
              activeId={conversationId}
              unreadTotal={list.unread_total}
              bind:filter={messageState.listFilter}
              subHeading={conversationId !== null}
              hasMore={Boolean(list.next_before)}
              {loadingMore}
              marking={markingAll}
              {networkName}
              drafted={(id) => Boolean(messageState.drafts[id]?.text.trim())}
              {onnavigate}
              onloadmore={() => void loadMore()}
              onmarkall={() => void markAllRead()}
            />
          {:else}
            <div class="empty-state">
              <h2>No conversations yet</h2>
              <p>
                They appear within a minute after a radio is connected. To write
                to one radio, open it on the map.
              </p>
            </div>
          {/if}
          {#if canSend}
            <NewConversation
              bind:form={messageState.opening}
              radios={list.radios}
              {snapshot}
              onopened={(next) => {
                accept(next);
                onvisit(`/messages/${next.id}`);
              }}
              {onexpired}
            />
          {/if}
          {#if isAdmin}
            <Advanced
              label="Advanced: stored messages and older packets"
              bind:open={messageState.decoding.open}
            >
              <StorageSettings
                policies={list.policies}
                {onnavigate}
                onchanged={(deleted) => {
                  if (deleted) {
                    clearCopies({ kind: "all" });
                    deletedRevision += 1;
                  }
                  searchBridge.noteChanged();
                  refresh.requestPriority("all");
                }}
                {onexpired}
              />
              <DecodingPanel
                bind:form={messageState.decoding}
                policies={list.policies}
                onchanged={() => refresh.requestBackground("all")}
                {onexpired}
              />
            </Advanced>
          {/if}
        {/if}
      {/if}
    </section>
    {#if conversationId !== null}
      <section class="page-column messages-thread" aria-label={title}>
        <div class="messages-thread-head">
          <h1 id="page-heading" class="messages-title" tabindex="-1">
            <bdi>{title}</bdi>
          </h1>
          <p class="metadata messages-readers">{readers}</p>
          <div class="messages-thread-actions">
            {#if searchBridge.openedFromSearch}
              <!-- On a wide screen the open results are beside the conversation. -->
              <span
                class={{ "messages-back-results": searchBridge.paneVisible }}
              >
                <Button
                  variant="quiet"
                  onclick={() => searchBridge.backToResults()}
                >
                  Back to results
                </Button>
              </span>
            {/if}
            <button
              type="button"
              class="messages-icon-btn is-filled"
              aria-label="Search this conversation"
              data-tip="Search this conversation"
              onclick={() => searchBridge.openInThread()}
            >
              <MessageIcon name="search" />
            </button>
            {#if nextUnread}
              <Button onclick={() => onvisit(`/messages/${nextUnread.id}`)}>
                Next<span class="messages-wide-only">&nbsp;unread</span>
              </Button>
            {/if}
          </div>
        </div>
        {#key conversationId}
          <Thread
            {conversationId}
            {snapshot}
            {messageRevision}
            {deletedRevision}
            {now}
            {canSend}
            {isAdmin}
            canTurnOn={isAdmin && permissions.includes("radio:command")}
            place={several && selected
              ? `On ${networkName(selected.network_id)}, with ${
                  selected.nodes
                    .filter((node) => node.own)
                    .map(nodeName)
                    .join(" and ") || "every radio that has this channel"
                }.`
              : ""}
            bind:readers
            {searchBridge}
            scrollTops={messageState.scrollTops}
            bind:drafts={messageState.drafts}
            bind:reactions={messageState.reactions}
            onchanged={accept}
            onclear={clearCopies}
            ondeleted={(target) => {
              clearCopies(target);
              searchBridge.noteChanged();
              refresh.requestPriority("all");
            }}
            {onexpired}
          />
        {/key}
      </section>
    {:else}
      <section class="messages-empty-pane" aria-label="Conversation">
        <div class="empty-state">
          <h2>Select a conversation</h2>
          <p>Choose a channel or direct conversation from the list.</p>
        </div>
      </section>
    {/if}
  </div>
  <PanelResize />
{/if}
