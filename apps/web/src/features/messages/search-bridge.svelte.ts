import { tick, untrack } from "svelte";
import { isPermissionDenied, isUnauthorized } from "../../shared/api";
import { createMessageChangeTracker } from "../../shared/message-change";
import type { Message } from "../../shared/messages-api";
import {
  type MessageSearchHit,
  type MessageSearchInput,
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
  searchErrorMessage,
  splitSearchTerms,
} from "./search";
import { createSearchState, type MessageSessionState } from "./session";
import type { SearchBridge, SearchJumpTarget } from "./thread-store-types";

const PAGE_LIMIT = 25;
const REFRESH_PAGE_LIMIT = 50;
const MAX_REFRESH_PAGES = 10;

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
  let staleWhileHidden = session.search.hits.length > 0;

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

  function abortVisible(): void {
    visibleController?.abort();
    visibleController = null;
  }

  function applyResults(
    nextHits: readonly MessageSearchHit[],
    nextBefore: string | null,
    unsearchableChannels: string[],
    unsearchableChannelsTruncated: boolean,
    missingTextCount: number,
    preserveSelected: boolean,
  ): void {
    const previousSelectedId = preserveSelected
      ? (selectedHit?.message.id ?? null)
      : null;
    session.search.hits = [...nextHits];
    session.search.nextBefore = nextBefore;
    session.search.unsearchableChannels = unsearchableChannels;
    session.search.unsearchableChannelsTruncated =
      unsearchableChannelsTruncated;
    session.search.missingTextCount = missingTextCount;
    session.search.selectedIndex = previousSelectedId
      ? nextHits.findIndex((item) => item.message.id === previousSelectedId)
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
      const targetCount = Math.max(PAGE_LIMIT, hits.length);
      const collected: MessageSearchHit[] = [];
      let before: string | null = null;
      let lastPage = null;

      try {
        for (let pages = 0; pages < MAX_REFRESH_PAGES; pages += 1) {
          const remaining = targetCount - collected.length;
          const limit = Math.min(
            REFRESH_PAGE_LIMIT,
            Math.max(PAGE_LIMIT, remaining),
          );
          const page = await searchMessages(
            { ...snapshotSubmitted, before, limit },
            signal,
          );
          if (signal.aborted) return;
          lastPage = page;
          collected.push(...page.hits);
          before = page.next_before;
          if (!before || collected.length >= targetCount) break;
        }
        if (
          signal.aborted ||
          !lastPage ||
          submitted !== snapshotSubmitted ||
          loading ||
          loadingMore
        ) {
          return;
        }
        retentionDays = lastPage.retention_days;
        applyResults(
          collected,
          lastPage.next_before,
          lastPage.unsearchable_channels.map(channelDisplayName),
          lastPage.unsearchable_channels_truncated,
          lastPage.missing_text_count,
          true,
        );
        hasSearched = true;
      } catch (failure) {
        if (signal.aborted) return;
        if (isUnauthorized(failure)) options.onexpired();
        else if (isPermissionDenied(failure)) clear();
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
    append: boolean,
  ): Promise<void> {
    const before = append ? session.search.nextBefore : null;
    if (append && (!before || loadingMore || loading)) return;

    backgroundRefresh.reset();
    staleWhileHidden = false;
    if (!append) abortVisible();
    const nextController = new AbortController();
    visibleController = nextController;
    if (append) loadingMore = true;
    else {
      loading = true;
      error = "";
    }

    try {
      const page = await searchMessages(
        { ...input, before, limit: PAGE_LIMIT },
        nextController.signal,
      );
      if (nextController.signal.aborted) return;
      retentionDays = page.retention_days;
      const merged = append ? [...hits, ...page.hits] : page.hits;
      applyResults(
        merged,
        page.next_before,
        page.unsearchable_channels.map(channelDisplayName),
        page.unsearchable_channels_truncated,
        page.missing_text_count,
        append,
      );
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
      if (visibleController === nextController) visibleController = null;
      loading = false;
      loadingMore = false;
      flushDeferredRefresh();
    }
  }

  async function runSearch(
    mode: "submit" | "more" | "retry" = "submit",
  ): Promise<void> {
    if (mode === "more") {
      if (submitted) await executeVisible(submitted, true);
      return;
    }
    if (mode === "retry" && submitted) {
      await executeVisible(submitted, false);
      return;
    }
    const input = buildFormInput();
    submitted = input;
    if (!input) {
      abortVisible();
      backgroundRefresh.reset();
      deferredRefresh = false;
      staleWhileHidden = false;
      loading = false;
      loadingMore = false;
      hasSearched = false;
      error = "";
      applyResults([], null, [], false, 0, false);
      return;
    }
    await executeVisible(input, false);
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

  function clear(): void {
    abortVisible();
    backgroundRefresh.reset();
    deferredRefresh = false;
    staleWhileHidden = false;
    session.search = createSearchState();
    submitted = null;
    jumpTarget = null;
    loading = false;
    loadingMore = false;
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
      staleWhileHidden = false;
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
      return loading;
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
      return inMatchedConversation;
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
      abortVisible();
      backgroundRefresh.reset();
      session.search.open = false;
      void tick().then(() => {
        document.getElementById("messages-search-open")?.focus();
      });
    },
    reset() {
      abortVisible();
      backgroundRefresh.reset();
      deferredRefresh = false;
      staleWhileHidden = false;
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
      loading = false;
      loadingMore = false;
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
    pruneDeleted(messages: readonly Message[]) {
      if (!hits.length) return;
      const missingIds: Record<string, true> = {};
      let hasMissing = false;
      for (const item of messages) {
        if (item.text === null || item.text_state !== "stored") {
          missingIds[item.id] = true;
          hasMissing = true;
        }
      }
      if (!hasMissing) return;
      const remaining = hits.filter((hit) => !missingIds[hit.message.id]);
      if (remaining.length === hits.length) return;
      const currentId = selectedHit?.message.id ?? null;
      session.search.hits = remaining;
      session.search.selectedIndex = currentId
        ? remaining.findIndex((hit) => hit.message.id === currentId)
        : -1;
    },
    clear,
    noteChanged,
  };
}
