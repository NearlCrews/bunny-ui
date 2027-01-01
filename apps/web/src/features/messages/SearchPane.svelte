<script lang="ts">
  import { onMount } from "svelte";
  import { pluralize, shortTime } from "../../shared/format";
  import type { Conversation } from "../../shared/messages-api";
  import {
    chosenRadio,
    type Named,
    radioChoices,
    radioOptions,
  } from "../../shared/radio-choice";
  import type { Snapshot } from "../../shared/types";
  import Button from "../../ui/Button.svelte";
  import Suggest from "../../ui/Suggest.svelte";
  import { conversationTitle, nodeName, textLabel } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import {
    highlightSegments,
    hitConversationTitle,
    MAX_SEARCH_QUERY,
    shortConversationTitle,
    splitSearchTerms,
    unsearchableSummary,
  } from "./search";
  import type { SearchController } from "./search-bridge.svelte";
  import type { MessageSessionState, SearchDateRange } from "./session";

  let {
    session,
    conversations,
    snapshot,
    activeConversation,
    searchBridge,
    onselect,
    onclose,
    onexpired: _onexpired,
  }: {
    session: MessageSessionState;
    conversations: readonly Conversation[];
    snapshot: Snapshot | null;
    activeConversation: Conversation | null;
    searchBridge?: SearchController;
    onselect: (conversationId: string, messageId: string) => void;
    onclose: () => void;
    onexpired?: () => void;
  } = $props();

  const id = $props.id();
  let queryInput = $state<HTMLInputElement>();

  onMount(() => {
    searchBridge?.setPaneMounted(true);
    queryInput?.focus();
    return () => {
      searchBridge?.setPaneMounted(false);
    };
  });

  const search = $derived(session.search);
  const hits = $derived(searchBridge?.hits ?? []);
  const terms = $derived(splitSearchTerms(search.query));
  const now = $derived(new Date());

  const scopeConversation = $derived(
    activeConversation ??
      (searchBridge?.scopeConversationId
        ? (conversations.find(
            (item) => item.id === searchBridge.scopeConversationId,
          ) ?? null)
        : null),
  );
  const shortTitle = $derived(shortConversationTitle(scopeConversation));

  const peopleChoices = $derived.by(() => {
    const seen: Record<string, true> = {};
    const list: Named[] = [];
    const add = (
      nodeId: string,
      name: string,
      nativeId?: string | null,
      networkId?: string,
    ): void => {
      if (!nodeId || seen[nodeId]) return;
      seen[nodeId] = true;
      list.push({
        id: nodeId,
        name: name || nativeId || nodeId,
        native_id: nativeId,
        network_id: networkId,
      });
    };
    for (const node of snapshot?.nodes ?? []) {
      if (node.protocol === "meshtastic") {
        add(node.id, node.name, node.native_id, node.network_id);
      }
    }
    for (const conv of conversations) {
      for (const node of conv.nodes) {
        add(node.id, nodeName(node), node.native_id, conv.network_id);
      }
      if (conv.latest) {
        add(
          conv.latest.sender.id,
          nodeName(conv.latest.sender),
          conv.latest.sender.native_id,
          conv.network_id,
        );
      }
    }
    for (const hit of hits) {
      add(
        hit.message.sender.id,
        nodeName(hit.message.sender),
        hit.message.sender.native_id,
      );
    }
    return radioChoices(list);
  });
  const peopleOptions = $derived(radioOptions(peopleChoices));

  const conversationChoices = $derived(
    radioChoices(
      conversations.map((item) => ({
        id: item.id,
        name: conversationTitle(item),
        network_id: item.network_id,
      })),
    ),
  );
  const conversationOptions = $derived(radioOptions(conversationChoices));

  const summaryText = $derived.by(() => {
    if (!hits.length) return "";
    if (search.nextBefore) {
      return `Showing ${hits.length.toLocaleString("en-US")} matches (more available)`;
    }
    const count = pluralize(hits.length, "match", "matches");
    return search.scope === "conversation"
      ? `${count} in ${shortTitle}`
      : `${count} across saved conversations`;
  });

  const unsearchableText = $derived(
    unsearchableSummary(
      search.unsearchableChannels,
      search.unsearchableChannelsTruncated,
      search.missingTextCount,
    ),
  );

  function setScope(next: "all" | "conversation"): void {
    if (search.scope === next) return;
    search.scope = next;
    void searchBridge?.runSearch();
  }

  function updatePerson(value: string): void {
    search.senderEntry = value;
    const picked = chosenRadio(peopleChoices, value);
    const nextId = value.trim() ? (picked?.id ?? null) : null;
    if (nextId !== search.senderId) {
      search.senderId = nextId;
      void searchBridge?.runSearch();
    }
  }

  function updateConversation(value: string): void {
    search.conversationEntry = value;
    const picked = chosenRadio(conversationChoices, value);
    const nextId = value.trim() ? (picked?.id ?? null) : null;
    if (nextId !== search.conversationFilter) {
      search.conversationFilter = nextId;
      void searchBridge?.runSearch();
    }
  }

  function updateDate(value: SearchDateRange): void {
    search.days = value;
    void searchBridge?.runSearch();
  }

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    void searchBridge?.runSearch();
  }

  function clearQuery(): void {
    search.query = "";
    queryInput?.focus();
    void searchBridge?.runSearch();
  }

  function chooseHit(index: number): void {
    const hit = hits[index];
    if (!hit) return;
    if (searchBridge) searchBridge.selectHit(index);
    else onselect(hit.conversation_id, hit.message.id);
  }
</script>

<div class="messages-search">
  <div class="messages-search-head">
    <h1 id="page-heading" tabindex="-1">Search messages</h1>
    <div class="messages-search-head-actions">
      <Button variant="quiet" onclick={() => searchBridge?.reset()}>
        Reset
      </Button>
      <Button variant="quiet" onclick={onclose}>Close</Button>
    </div>
  </div>

  {#if scopeConversation}
    <div class="search-scope" role="group" aria-label="Search scope">
      <button
        type="button"
        class={["search-scope-btn", { "is-active": search.scope === "all" }]}
        aria-pressed={search.scope === "all"}
        onclick={() => setScope("all")}
      >
        All conversations
      </button>
      <button
        type="button"
        class={[
          "search-scope-btn",
          { "is-active": search.scope === "conversation" },
        ]}
        aria-pressed={search.scope === "conversation"}
        onclick={() => setScope("conversation")}
      >
        In <bdi>{shortTitle}</bdi>
      </button>
    </div>
  {/if}

  <form class="messages-search-form" onsubmit={submit}>
    <div class="ui-field">
      <label for="messages-search-query">Search stored message text</label>
      <div class="search-input-wrap">
        <span class="search-input-icon" aria-hidden="true">
          <MessageIcon name="search" size="small" />
        </span>
        <input
          bind:this={queryInput}
          id="messages-search-query"
          class="search-query-input"
          type="search"
          maxlength={MAX_SEARCH_QUERY}
          autocomplete="off"
          bind:value={search.query}
        />
        {#if search.query}
          <button
            type="button"
            class="messages-icon-btn search-clear-btn"
            aria-label="Clear search"
            onclick={clearQuery}
          >
            <MessageIcon name="close" size="small" />
          </button>
        {/if}
      </div>
    </div>

    <div class="search-filters-row">
      <div class="ui-field">
        <label for={`${id}-person`}>Person</label>
        <Suggest
          id={`${id}-person`}
          options={peopleOptions}
          aria-describedby={`${id}-person-hint`}
          bind:value={() => search.senderEntry, updatePerson}
        />
        <span id={`${id}-person-hint`} class="sr-only">
          Leave empty for anyone.
        </span>
      </div>

      <div class="ui-field">
        <label for={`${id}-date`}>Date</label>
        <select id={`${id}-date`} bind:value={() => search.days, updateDate}>
          <option value="30d">Last 30 days</option>
          <option value="1d">Today</option>
          <option value="7d">Last 7 days</option>
        </select>
      </div>
    </div>

    {#if search.scope === "all"}
      <div class="ui-field">
        <label for={`${id}-conv`}>Conversation</label>
        <Suggest
          id={`${id}-conv`}
          options={conversationOptions}
          aria-describedby={`${id}-conv-hint`}
          bind:value={() => search.conversationEntry, updateConversation}
        />
        <span id={`${id}-conv-hint`} class="sr-only">
          Leave empty for all conversations.
        </span>
      </div>
    {/if}

    <Button type="submit" pending={searchBridge?.loading}>Search</Button>
  </form>

  <p class="metadata search-scope-note">
    Searches saved text on this server from the last {searchBridge?.retentionDays ??
      30} days. Text that expired, was deleted, or arrived on channels without saving
    cannot be searched.
  </p>

  {#if searchBridge?.error}
    <p class="field-error" role="alert">{searchBridge.error}</p>
    <Button onclick={() => void searchBridge.runSearch()}>Try again</Button>
  {:else if searchBridge?.loading}
    <p class="action-status" role="status">Searching saved messages…</p>
  {:else if !searchBridge?.hasSearched}
    <p class="metadata">
      Enter words or choose a filter to search saved messages.
    </p>
  {:else if !hits.length}
    <p class="metadata" role="status">No saved messages match your search.</p>
  {:else}
    <p class="search-summary" role="status">{summaryText}</p>
    <ol class="search-results">
      {#each hits as hit, index (hit.message.id)}
        <li>
          <button
            type="button"
            class={[
              "search-hit",
              { "is-selected": index === search.selectedIndex },
            ]}
            aria-current={index === search.selectedIndex ? "true" : undefined}
            onclick={() => chooseHit(index)}
          >
            <span class="search-hit-top">
              <span class="search-hit-conv">
                <bdi>{hitConversationTitle(hit)}</bdi>
              </span>
              <span class="metadata">{shortTime(hit.message.at, now)}</span>
            </span>
            <span class="search-hit-sender">
              <bdi>{nodeName(hit.message.sender)}</bdi>{hit.message.outgoing
                ? " (you)"
                : ""}
            </span>
            {#if hit.message.reply_preview}
              <span class="search-hit-reply metadata">
                Reply to <bdi>
                  {nodeName(hit.message.reply_preview.sender)}
                </bdi>:
                <bdi>
                  {hit.message.reply_preview.text ??
                    textLabel(hit.message.reply_preview)}
                </bdi>
              </span>
            {/if}
            <span class="search-hit-body" dir="auto">
              {#each highlightSegments(hit.message.text ?? "", terms) as segment, partIndex (partIndex)}{#if segment.hit}<mark
                    class="messages-hit"
                  >
                    {segment.text}
                  </mark>{:else}{segment.text}{/if}{/each}
            </span>
          </button>
        </li>
      {/each}
    </ol>
    {#if search.nextBefore}
      <Button
        pending={searchBridge?.loadingMore}
        onclick={() => void searchBridge?.runSearch(true)}
      >
        Load more matches
      </Button>
    {/if}
  {/if}

  {#if searchBridge?.hasSearched && !searchBridge?.error && unsearchableText}
    <p class="metadata search-unsearchable">{unsearchableText}</p>
  {/if}
</div>
