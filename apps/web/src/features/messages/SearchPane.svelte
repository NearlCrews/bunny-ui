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
  import PickField from "../../ui/PickField.svelte";
  import { conversationTitle, nodeName, textLabel } from "./labels";
  import MessageIcon from "./MessageIcon.svelte";
  import {
    hitConversationTitle,
    MAX_SEARCH_QUERY,
    shortConversationTitle,
    unsearchableSummary,
  } from "./search";
  import MessageText from "./MessageText.svelte";
  import type { SearchController } from "./search-bridge.svelte";
  import type { SearchDateRange } from "./session";

  let {
    conversations,
    snapshot,
    activeConversation,
    subHeading,
    searchBridge,
  }: {
    conversations: readonly Conversation[];
    snapshot: Snapshot | null;
    activeConversation: Conversation | null;
    /** An open conversation beside this pane has the heading of the page. */
    subHeading: boolean;
    searchBridge: SearchController;
  } = $props();

  const id = $props.id();
  let queryInput = $state<HTMLInputElement>();
  let personInput = $state<HTMLInputElement>();
  let conversationInput = $state<HTMLInputElement>();
  let personError = $state("");
  let conversationError = $state("");

  onMount(() => {
    searchBridge.setPaneMounted(true);
    queryInput?.focus();
    return () => {
      searchBridge.setPaneMounted(false);
    };
  });

  const search = $derived(searchBridge.session.search);
  const hits = $derived(searchBridge.hits);
  const terms = $derived(searchBridge.submittedTerms);
  const now = $derived(new Date());

  const scopeConversation = $derived(
    (search.scope === "all" && activeConversation) ||
      (conversations.find((item) => item.id === search.scopeConversationId) ??
        null),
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

  function validateFilters(moveFocus: boolean): boolean {
    const personTyped = search.senderEntry.trim();
    const personMatch = personTyped
      ? chosenRadio(peopleChoices, personTyped)
      : undefined;
    if (personTyped && !personMatch) {
      personError = "Choose a person from the list, or leave it empty.";
      if (moveFocus) personInput?.focus();
      return false;
    }
    search.senderId = personMatch?.id ?? null;
    personError = "";

    if (search.scope === "all") {
      const convTyped = search.conversationEntry.trim();
      const convMatch = convTyped
        ? chosenRadio(conversationChoices, convTyped)
        : undefined;
      if (convTyped && !convMatch) {
        conversationError =
          "Choose a conversation from the list, or leave it empty.";
        if (moveFocus) conversationInput?.focus();
        return false;
      }
      search.conversationFilter = convMatch?.id ?? null;
    }
    conversationError = "";
    return true;
  }

  function setScope(next: "all" | "conversation"): void {
    if (search.scope === next) return;
    searchBridge.setScope(next);
    conversationError = "";
    if (validateFilters(false)) void searchBridge.runSearch();
  }

  function updatePick(
    value: string,
    choices: readonly [string, Named][],
    getId: () => string | null,
    setId: (id: string | null) => void,
    clearError: () => void,
  ): void {
    clearError();
    const trimmed = value.trim();
    if (!trimmed) {
      if (getId() !== null) {
        setId(null);
        if (validateFilters(false)) void searchBridge.runSearch();
      }
      return;
    }
    const picked = chosenRadio(choices, trimmed);
    if (picked && picked.id !== getId()) {
      setId(picked.id);
      if (validateFilters(false)) void searchBridge.runSearch();
    }
  }

  const updatePerson = (value: string): void => {
    search.senderEntry = value;
    updatePick(
      value,
      peopleChoices,
      () => search.senderId,
      (next) => (search.senderId = next),
      () => (personError = ""),
    );
  };

  const updateConversation = (value: string): void => {
    search.conversationEntry = value;
    updatePick(
      value,
      conversationChoices,
      () => search.conversationFilter,
      (next) => (search.conversationFilter = next),
      () => (conversationError = ""),
    );
  };

  function updateDate(value: SearchDateRange): void {
    search.days = value;
    if (validateFilters(true)) void searchBridge.runSearch();
  }

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    if (!validateFilters(true)) return;
    void searchBridge.runSearch();
  }

  function clearQuery(): void {
    search.query = "";
    queryInput?.focus();
    if (validateFilters(false)) void searchBridge.runSearch();
  }

  function reset(): void {
    personError = "";
    conversationError = "";
    searchBridge.reset();
  }
</script>

<div class="messages-search">
  <div class="messages-search-head">
    {#if subHeading}
      <h2 class="messages-pane-title">Search messages</h2>
    {:else}
      <h1 id="page-heading" tabindex="-1">Search messages</h1>
    {/if}
    <div class="messages-search-head-actions">
      <Button variant="quiet" onclick={reset}>Reset</Button>
      <Button variant="quiet" onclick={() => searchBridge.close()}>
        Close
      </Button>
    </div>
  </div>

  {#if scopeConversation}
    <div class="search-scope" role="group" aria-label="Search scope">
      <button
        type="button"
        class={["search-scope-btn", { "is-chosen": search.scope === "all" }]}
        aria-pressed={search.scope === "all"}
        onclick={() => setScope("all")}
      >
        All conversations
      </button>
      <button
        type="button"
        class={[
          "search-scope-btn",
          { "is-chosen": search.scope === "conversation" },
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
      <label for="messages-search-query">Words</label>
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
      <PickField
        id={`${id}-person`}
        label="Person"
        options={peopleOptions}
        error={personError}
        unlisted={personError ||
        !search.senderEntry.trim() ||
        chosenRadio(peopleChoices, search.senderEntry)
          ? ""
          : "Choose a person from the list, or leave it empty."}
        bind:inputElement={personInput}
        bind:value={() => search.senderEntry, updatePerson}
      />

      <div class="ui-field">
        <label for={`${id}-date`}>Date</label>
        <select id={`${id}-date`} bind:value={() => search.days, updateDate}>
          <option value="30d">Any time</option>
          <option value="1d">Today</option>
          <option value="7d">Last 7 days</option>
        </select>
      </div>
    </div>

    {#if search.scope === "all"}
      <PickField
        id={`${id}-conv`}
        label="Conversation"
        options={conversationOptions}
        error={conversationError}
        unlisted={conversationError ||
        !search.conversationEntry.trim() ||
        chosenRadio(conversationChoices, search.conversationEntry)
          ? ""
          : "Choose a conversation from the list, or leave it empty."}
        bind:inputElement={conversationInput}
        bind:value={() => search.conversationEntry, updateConversation}
      />
    {/if}

    <Button type="submit" pending={searchBridge.loading}>Find matches</Button>
  </form>

  <p class="metadata search-scope-note">
    Searches saved text on this server{searchBridge.retentionDays
      ? `, from the last ${pluralize(searchBridge.retentionDays, "day")}`
      : ""}. Text that expired, was deleted, or arrived on channels without
    saving cannot be searched.
  </p>

  {#if searchBridge.error}
    <p class="field-error" role="alert">{searchBridge.error}</p>
    <Button onclick={() => void searchBridge.runSearch("retry")}>
      Try again
    </Button>
  {:else if searchBridge.loading}
    <p class="action-status" role="status">Searching saved messages…</p>
  {:else if !searchBridge.hasSearched}
    <p class="metadata">
      Enter words or choose a filter to search saved messages.
    </p>
  {:else if !hits.length}
    <p class="metadata" role="status">No saved messages match your search.</p>
  {:else}
    <p class="search-summary" role="status">{summaryText}</p>
    <ol class="search-results">
      {#each hits as hit, index (hit.message.id)}
        {const network = $derived(
          conversations.find((item) => item.id === hit.conversation_id)
            ?.network_id,
        )}
        <li>
          <button
            type="button"
            class={[
              "search-hit",
              { "is-chosen": index === search.selectedIndex },
            ]}
            aria-current={index === search.selectedIndex ? "true" : undefined}
            onclick={() => searchBridge.selectHit(index)}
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
                  <MessageText
                    text={hit.message.reply_preview.text ??
                      textLabel(hit.message.reply_preview)}
                    {network}
                  />
                </bdi>
              </span>
            {/if}
            <span class="search-hit-body" dir="auto">
              <MessageText text={hit.message.text ?? ""} {terms} {network} />
            </span>
          </button>
        </li>
      {/each}
    </ol>
    {#if search.nextBefore}
      <Button
        pending={searchBridge.loadingMore}
        onclick={() => void searchBridge.runSearch("more")}
      >
        Load more matches
      </Button>
    {/if}
  {/if}

  {#if searchBridge.hasSearched && !searchBridge.error && unsearchableText}
    <p class="metadata search-unsearchable">{unsearchableText}</p>
  {/if}
</div>
