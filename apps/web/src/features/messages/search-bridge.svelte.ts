import { tick, untrack } from "svelte";
import { isPermissionDenied, isUnauthorized } from "../../shared/api";
import { createMessageChangeTracker } from "../../shared/message-change";
import {
  type MessageSearchHit,
  type MessageSearchInput,
  type MessageSearchPage,
  searchMessages,
} from "../../shared/messages-search-api";
import {
  CoalescedRefresh,
  LIVE_BACKGROUND_DELAY,
  onRefreshRequested,
} from "../../shared/pending-refresh";
import type { Snapshot } from "../../shared/types";
import {
  channelDisplayName,
  dateRangeBounds,
  fetchSearchPages,
  SEARCH_PAGE_LIMIT,
  searchErrorMessage,
  splitSearchTerms,
} from "./search";
import { createSearchState, type MessageSessionState } from "./session";
import { clearDeletedCopies, type DeletedCopyTarget } from "./thread";
import type { SearchBridge, SearchJumpTarget } from "./thread-store-types";

type SubmittedSearch = Omit<MessageSearchInput, "before" | "limit">;

export interface CreateSearchBridgeOptions {
  session: MessageSessionState;
  conversationId: () => string | null;
  snapshot: () => Snapshot | null;
  messageRevision: () => number;
  onvisit: (path: string, moveFocus?: boolean) => void;
  onexpired: () => void;
}

export interface SearchController extends SearchBridge {
  readonly session: MessageSessionState;
  readonly hits: readonly MessageSearchHit[];
  readonly submittedTerms: readonly string[];
  readonly loading: boolean;
  readonly loadingMore: boolean;
  readonly hasSearched: boolean;
  readonly error: string;
  /** Unknown before the first search. */
  readonly retentionDays: number | null;
  setPaneMounted(mounted: boolean): void;
  openAll(): void;
  close(): void;
  reset(): void;
  setScope(scope: "all" | "conversation"): void;
  runSearch(mode?: "submit" | "more" | "retry"): Promise<void>;
  selectHit(index: number): void;
  clearCopies(target: DeletedCopyTarget): void;
  clear(): void;
  noteChanged(): void;
}

export function createSearchBridge(
  options: CreateSearchBridgeOptions,
): SearchController {
  const { session } = options;
  let paneMounted = $state(false);
  let jumpTarget = $state.raw<SearchJumpTarget | null>(null);
  let jumpNonce = 0;
  let loading = $state(false);
  let loadingMore = $state(false);
  let hasSearched = $state(session.search.hits.length > 0);
  let error = $state("");
  let retentionDays = $state<number | null>(null);
  let visibleController: AbortController | null = null;
  let deferredRefresh = false;
  // Matches that were kept while another page was open can name text deleted since.
  let staleWhileHidden = $state(session.search.hits.length > 0);
  let preservedSelectedId: string | null = null;
  let preservedTargetCount = SEARCH_PAGE_LIMIT;
  /** What lost its text since the last request began. Its answer can still hold that text. */
  let cleared: DeletedCopyTarget[] = [];

  const hits = $derived(session.search.hits as MessageSearchHit[]);
  const selectedHit = $derived(
    session.search.selectedIndex >= 0
      ? (hits[session.search.selectedIndex] ?? null)
      : null,
  );
  const inMatchedConversation = $derived(
    Boolean(
      session.search.openedFromSearch &&
        selectedHit &&
        selectedHit.conversation_id === options.conversationId(),
    ),
  );
  const paneVisible = $derived(paneMounted && session.search.open);

  function buildFormInput(): SubmittedSearch | null {
    const query = session.search.query.trim();
    const conversationId =
      session.search.scope === "conversation"
        ? session.search.scopeConversationId
        : session.search.conversationFilter;
    const senderId = session.search.senderId;
    const bounded = session.search.days !== "30d";
    if (!query && !conversationId && !senderId && !bounded) return null;
    const range = bounded ? dateRangeBounds(session.search.days) : null;
    return {
      query,
      conversation_id: conversationId,
      sender_id: senderId,
      since: range?.since ?? null,
      until: range?.until ?? null,
    };
  }

  let submitted = $state.raw<SubmittedSearch | null>(
    session.search.hits.length > 0 ? buildFormInput() : null,
  );
  const submittedTerms = $derived(
    submitted?.query ? splitSearchTerms(submitted.query) : [],
  );
  const highlightTerms = $derived(inMatchedConversation ? submittedTerms : []);
  const inUse = $derived(
    Boolean(submitted && (paneVisible || inMatchedConversation)),
  );

  /** The match that is selected now, or the one that waits for its results. */
  const keptMatch = (): string | null =>
    selectedHit?.message.id ?? preservedSelectedId;

  function abortVisible(): void {
    visibleController?.abort();
    visibleController = null;
    loading = false;
    loadingMore = false;
  }

  function applyResults(
    page: MessageSearchPage | null,
    found: readonly MessageSearchHit[],
    selectedId: string | null,
  ): void {
    const nextHits = cleared.reduce(
      (left, target) => clearDeletedCopies({ hits: left }, target).hits ?? left,
      found,
    );
    if (page) retentionDays = page.retention_days;
    session.search.hits = [...nextHits];
    session.search.nextBefore = page?.next_before ?? null;
    session.search.unsearchableChannels = page
      ? page.unsearchable_channels.map(channelDisplayName)
      : [];
    session.search.unsearchableChannelsTruncated =
      page?.unsearchable_channels_truncated ?? false;
    session.search.missingTextCount = page?.missing_text_count ?? 0;
    session.search.selectedIndex = selectedId
      ? nextHits.findIndex((item) => item.message.id === selectedId)
      : -1;
  }

  const backgroundRefresh = new CoalescedRefresh<"refresh">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "queue",
    execute: async ({ signal }) => {
      if (!submitted || !inUse) return;
      if (loading || loadingMore) {
        deferredRefresh = true;
        return;
      }
      const snapshotSubmitted = submitted;
      const wasStale = staleWhileHidden;
      const targetCount = Math.max(
        SEARCH_PAGE_LIMIT,
        hits.length,
        preservedTargetCount,
      );
      cleared = [];

      try {
        const result = await fetchSearchPages(
          searchMessages,
          snapshotSubmitted,
          targetCount,
          signal,
        );
        if (
          signal.aborted ||
          !result ||
          submitted !== snapshotSubmitted ||
          loading ||
          loadingMore
        ) {
          return;
        }
        const { hits: collected, lastPage } = result;
        const selectedId = keptMatch();
        staleWhileHidden = false;
        preservedSelectedId = null;
        preservedTargetCount = SEARCH_PAGE_LIMIT;
        error = "";
        applyResults(lastPage, collected, selectedId);
        hasSearched = true;
      } catch (failure) {
        if (signal.aborted) return;
        if (isUnauthorized(failure)) options.onexpired();
        else if (isPermissionDenied(failure)) clear();
        else if (wasStale) {
          preservedSelectedId = keptMatch();
          preservedTargetCount = targetCount;
          staleWhileHidden = false;
          applyResults(null, [], null);
          error = searchErrorMessage(failure);
        }
      }
    },
  });

  function flushDeferredRefresh(): void {
    if (deferredRefresh && submitted && inUse && !loading && !loadingMore) {
      deferredRefresh = false;
      backgroundRefresh.requestBackground("refresh");
    }
  }

  async function executeVisible(
    input: SubmittedSearch,
    mode: "submit" | "more" | "retry",
  ): Promise<void> {
    const append = mode === "more";
    const before = append ? session.search.nextBefore : null;
    if (append && (!before || loadingMore || loading)) return;

    // One more page does not replace a refresh of the pages before it.
    if (append && (backgroundRefresh.active || backgroundRefresh.pending))
      deferredRefresh = true;
    backgroundRefresh.reset();
    cleared = [];
    staleWhileHidden = false;
    if (!append) abortVisible();
    const nextController = new AbortController();
    visibleController = nextController;
    if (append) loadingMore = true;
    else {
      loading = true;
      error = "";
    }

    const targetCount =
      mode === "retry" ? preservedTargetCount : SEARCH_PAGE_LIMIT;

    try {
      if (mode === "retry" && targetCount > SEARCH_PAGE_LIMIT) {
        const result = await fetchSearchPages(
          searchMessages,
          input,
          targetCount,
          nextController.signal,
        );
        if (nextController.signal.aborted || !result) return;
        const selectedId = keptMatch();
        preservedSelectedId = null;
        preservedTargetCount = SEARCH_PAGE_LIMIT;
        applyResults(result.lastPage, result.hits, selectedId);
      } else {
        const page = await searchMessages(
          { ...input, before, limit: SEARCH_PAGE_LIMIT },
          nextController.signal,
        );
        if (nextController.signal.aborted) return;
        const selectedId = mode === "submit" ? null : keptMatch();
        if (mode !== "more") {
          preservedSelectedId = null;
          preservedTargetCount = SEARCH_PAGE_LIMIT;
        }
        applyResults(
          page,
          append ? [...hits, ...page.hits] : page.hits,
          selectedId,
        );
      }
      hasSearched = true;
      error = "";
    } catch (failure) {
      if (nextController.signal.aborted) return;
      if (isUnauthorized(failure)) {
        options.onexpired();
      } else if (isPermissionDenied(failure)) {
        clear();
      } else {
        error = searchErrorMessage(failure);
      }
    } finally {
      if (visibleController === nextController) {
        visibleController = null;
        loading = false;
        loadingMore = false;
        flushDeferredRefresh();
      }
    }
  }

  async function runSearch(
    mode: "submit" | "more" | "retry" = "submit",
  ): Promise<void> {
    if (mode === "more") {
      if (submitted) await executeVisible(submitted, "more");
      return;
    }
    if (mode === "retry" && submitted) {
      await executeVisible(submitted, "retry");
      return;
    }
    const input = buildFormInput();
    submitted = input;
    preservedSelectedId = null;
    preservedTargetCount = SEARCH_PAGE_LIMIT;
    if (!input) {
      abortVisible();
      backgroundRefresh.reset();
      deferredRefresh = false;
      staleWhileHidden = false;
      hasSearched = false;
      error = "";
      applyResults(null, [], null);
      return;
    }
    await executeVisible(input, "submit");
  }

  function ensurePaneVisible(): void {
    void tick().then(() => {
      const searchInput = document.getElementById("messages-search-query");
      if (!searchInput?.getClientRects().length) {
        options.onvisit("/messages", false);
      } else {
        searchInput.focus();
      }
    });
  }

  /** One conversation means the open one. On a narrow screen it is the one that was left. */
  function setScope(scope: "all" | "conversation"): void {
    if (scope === "conversation")
      session.search.scopeConversationId =
        options.conversationId() ?? session.search.scopeConversationId;
    session.search.scope = scope;
  }

  function selectHit(index: number): void {
    const hit = hits[index];
    if (!hit) return;
    session.search.selectedIndex = index;
    session.search.openedFromSearch = true;
    jumpNonce += 1;
    jumpTarget = {
      conversationId: hit.conversation_id,
      messageId: hit.message.id,
      nonce: jumpNonce,
    };
    if (options.conversationId() !== hit.conversation_id) {
      options.onvisit(`/messages/${hit.conversation_id}`);
    }
  }

  function clearCopies(target: DeletedCopyTarget): void {
    if (loading || loadingMore || backgroundRefresh.active)
      cleared.push(target);
    if (!hits.length) return;
    const left = clearDeletedCopies({ hits }, target).hits;
    if (!left || left === hits) return;
    const currentId = selectedHit?.message.id ?? null;
    session.search.hits = [...left];
    session.search.selectedIndex = currentId
      ? left.findIndex((hit) => hit.message.id === currentId)
      : -1;
  }

  function clear(): void {
    abortVisible();
    backgroundRefresh.reset();
    deferredRefresh = false;
    staleWhileHidden = false;
    preservedSelectedId = null;
    preservedTargetCount = SEARCH_PAGE_LIMIT;
    session.search = createSearchState();
    submitted = null;
    jumpTarget = null;
    hasSearched = false;
    error = "";
  }

  function noteChanged(): void {
    if (!submitted) return;
    if (inUse) {
      backgroundRefresh.requestPriority("refresh", "refresh", "queue");
    } else {
      staleWhileHidden = true;
    }
  }

  // Refresh stored search hits only when messages change, and only while results or the match bar are in use.
  const messageChanges = createMessageChangeTracker(
    untrack(options.messageRevision),
  );
  $effect(() => {
    if (
      !messageChanges.check(
        options.snapshot()?.messages_cursor,
        options.messageRevision(),
      )
    )
      return;
    untrack(() => {
      if (!submitted) return;
      if (inUse) backgroundRefresh.requestBackground("refresh");
      else staleWhileHidden = true;
    });
  });

  // Catch up when results or the match bar become visible after a change occurred while hidden.
  $effect(() => {
    if (inUse && staleWhileHidden) {
      untrack(() => {
        if (submitted) {
          backgroundRefresh.requestPriority("refresh", "refresh", "queue");
        }
      });
    }
  });

  $effect(() => {
    const stopRefreshRequests = onRefreshRequested(() => {
      if (submitted && inUse) {
        backgroundRefresh.requestPriority("refresh", "refresh", "queue");
      } else if (submitted) {
        staleWhileHidden = true;
      }
    });
    return () => {
      stopRefreshRequests();
      abortVisible();
      backgroundRefresh.dispose();
    };
  });

  return {
    get session() {
      return session;
    },
    get hits() {
      return hits;
    },
    get submittedTerms() {
      return submittedTerms;
    },
    get loading() {
      return loading || staleWhileHidden;
    },
    get loadingMore() {
      return loadingMore;
    },
    get hasSearched() {
      return hasSearched;
    },
    get error() {
      return error;
    },
    get retentionDays() {
      return retentionDays;
    },
    get active() {
      return inMatchedConversation && !staleWhileHidden;
    },
    get highlightTerms() {
      return highlightTerms;
    },
    get selectedMessageId() {
      return inMatchedConversation ? (selectedHit?.message.id ?? null) : null;
    },
    get openedFromSearch() {
      return session.search.openedFromSearch;
    },
    get canStepPrev() {
      return session.search.selectedIndex > 0;
    },
    get canStepNext() {
      return (
        session.search.selectedIndex >= 0 &&
        session.search.selectedIndex < hits.length - 1
      );
    },
    get matchLabel() {
      if (session.search.selectedIndex < 0 || !hits.length) return "";
      const suffix = session.search.nextBefore ? "+" : "";
      return `Match ${session.search.selectedIndex + 1} of ${hits.length}${suffix}`;
    },
    get jumpTarget() {
      return jumpTarget;
    },
    get paneVisible() {
      return paneVisible;
    },
    setPaneMounted(mounted) {
      paneMounted = mounted;
    },
    openAll() {
      session.search.open = true;
      session.search.scope = "all";
      session.search.openedFromSearch = false;
    },
    setScope,
    openInThread() {
      session.search.open = true;
      setScope("conversation");
      session.search.openedFromSearch = false;
      ensurePaneVisible();
    },
    backToResults() {
      session.search.open = true;
      ensurePaneVisible();
    },
    close() {
      // Unfinished work runs again when its results are next in use.
      const unfinished =
        deferredRefresh ||
        backgroundRefresh.active ||
        backgroundRefresh.pending;
      if (loading) staleWhileHidden = true;
      abortVisible();
      session.search.open = false;
      if (inUse) flushDeferredRefresh();
      else {
        backgroundRefresh.reset();
        deferredRefresh = false;
        if (unfinished) staleWhileHidden = true;
      }
      void tick().then(() => {
        document.getElementById("messages-search-open")?.focus();
      });
    },
    reset() {
      abortVisible();
      backgroundRefresh.reset();
      deferredRefresh = false;
      staleWhileHidden = false;
      preservedSelectedId = null;
      preservedTargetCount = SEARCH_PAGE_LIMIT;
      const { scope, scopeConversationId } = session.search;
      session.search = {
        ...createSearchState(),
        open: true,
        scope,
        scopeConversationId,
      };
      submitted = null;
      hasSearched = false;
      error = "";
      void tick().then(() => {
        document.getElementById("messages-search-query")?.focus();
      });
    },
    runSearch,
    selectHit,
    stepPrev() {
      if (session.search.selectedIndex > 0) {
        selectHit(session.search.selectedIndex - 1);
      }
    },
    stepNext() {
      if (
        session.search.selectedIndex >= 0 &&
        session.search.selectedIndex < hits.length - 1
      ) {
        selectHit(session.search.selectedIndex + 1);
      }
    },
    clearJump(nonce) {
      if (jumpTarget?.nonce === nonce) jumpTarget = null;
    },
    clearCopies,
    clear,
    noteChanged,
  };
}
