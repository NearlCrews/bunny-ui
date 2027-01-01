<script lang="ts">
  import { untrack } from "svelte";
  import {
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
  } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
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
  import ConversationList from "./ConversationList.svelte";
  import DecodingPanel from "./DecodingPanel.svelte";
  import NewConversation from "./NewConversation.svelte";
  import SearchPane from "./SearchPane.svelte";
  import StorageSettings from "./StorageSettings.svelte";
  import Thread from "./Thread.svelte";
  import { ensureMessageSession, type MessageSessionHolder } from "./session";
  import { conversationTitle, nodeName } from "./labels";
  import { preserveRead, sortConversations } from "./thread";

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

  let list = $state.raw<Conversations | null>(null);
  // A deep link can confirm a read before the initial list arrives.
  let beforeList: Conversation | undefined;
  let error = $state("");
  const canRead = $derived(permissions.includes("messages:read"));
  const canSend = $derived(permissions.includes("messages:send"));
  const isAdmin = $derived(permissions.includes("admin"));
  const selected = $derived(
    list?.conversations.find((item) => item.id === conversationId),
  );
  const title = $derived(
    selected ? conversationTitle(selected) : "Conversation",
  );

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      try {
        const next = await messagesApi.conversations(signal);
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
    }
  });
  let lastMessagesCursor: string | null | undefined;
  let lastMessageRevision = untrack(() => messageRevision);
  $effect(() => {
    const cursor = snapshot?.messages_cursor ?? null;
    const revision = messageRevision;
    if (!canRead) return;
    const revisionChanged = revision !== lastMessageRevision;
    const cursorChanged =
      lastMessagesCursor !== undefined &&
      cursor !== null &&
      cursor !== lastMessagesCursor;
    lastMessageRevision = revision;
    if (cursor !== null) lastMessagesCursor = cursor;
    if (revisionChanged || cursorChanged)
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
    const conversations = sortConversations(
      previous
        ? list.conversations.map((item) =>
            item.id === next.id ? merged : item,
          )
        : [merged, ...list.conversations],
    );
    list = {
      ...list,
      unread_total: unreadTotal,
      conversations,
    };
    onunread?.(unreadTotal);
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
        "has-search": messageState.search.open,
      },
    ]}
  >
    <section class="page-column messages-list" aria-label="Conversations">
      {#if messageState.search.open}
        <SearchPane
          session={messageState}
          conversations={list?.conversations ?? []}
          {snapshot}
          activeConversation={selected ?? null}
          onselect={(targetConversationId) => {
            messageState.search.openedFromSearch = true;
            onvisit(`/messages/${targetConversationId}`);
          }}
          onclose={() => {
            messageState.search.open = false;
          }}
        />
      {:else}
        {#if conversationId === null}
          <h1 id="page-heading" tabindex="-1">Messages</h1>
        {:else}
          <h2 class="messages-pane-title">Messages</h2>
        {/if}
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
              activeId={conversationId}
              {networkName}
              drafted={(id) => Boolean(messageState.drafts[id]?.text.trim())}
              {onnavigate}
            />
            {#if list.truncated}<p class="metadata">
                Only the conversations with the newest messages are listed.
              </p>{/if}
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
                onchanged={() => refresh.requestPriority("all")}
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
        <h1 id="page-heading" class="messages-title" tabindex="-1">
          <bdi>{title}</bdi>
        </h1>
        {#key conversationId}
          <Thread
            {conversationId}
            {snapshot}
            {messageRevision}
            {canSend}
            {isAdmin}
            canTurnOn={isAdmin && permissions.includes("radio:command")}
            canCancel={canSend || permissions.includes("radio:command")}
            place={several && selected
              ? `On ${networkName(selected.network_id)}, with ${
                  selected.nodes
                    .filter((node) => node.own)
                    .map(nodeName)
                    .join(" and ") || "every radio that has this channel"
                }.`
              : ""}
            bind:drafts={messageState.drafts}
            bind:reactions={messageState.reactions}
            onchanged={accept}
            ondeleted={() => refresh.requestPriority("all")}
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
{/if}
