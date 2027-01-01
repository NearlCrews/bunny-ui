import { tick, untrack } from "svelte";
import { isPermissionDenied, isUnauthorized } from "../../shared/api";
import type { Conversation, Message } from "../../shared/messages-api";
import {
  type MessageSearchHit,
  type MessageSearchInput,
  searchMessages,
} from "../../shared/messages-search-api";
import type { Snapshot } from "../../shared/types";
import {
  channelDisplayName,
  dateRangeBounds,
  searchErrorMessage,
  splitSearchTerms,
} from "./search";
import { createSearchState, type MessageSessionState } from "./session";
import type { SearchBridge, SearchJumpTarget } from "./thread-store-types";

export interface CreateSearchBridgeOptions {
  session: MessageSessionState;
  conversationId: () => string | null;
  conversations: () => readonly Conversation[];
  snapshot: () => Snapshot | null;
  onvisit: (path: string, moveFocus?: boolean) => void;
  onexpired: () => void;
}

export interface SearchController extends SearchBridge {
  readonly session: MessageSessionState;
  readonly scopeConversationId: string | null;
  readonly hits: readonly MessageSearchHit[];
  readonly loading: boolean;
  readonly loadingMore: boolean;
  readonly hasSearched: boolean;
  readonly error: string;
  readonly retentionDays: number;
  readonly activeConversationId: string | null;
  setPaneMounted(mounted: boolean): void;
  openAll(): void;
  close(): void;
  reset(): void;
  runSearch(append?: boolean): Promise<void>;
  selectHit(index: number): void;
  openMatch(conversationId: string, messageId: string): void;
  clear(): void;
  noteChanged(): void;
}

export function createSearchBridge(
  options: CreateSearchBridgeOptions,
): SearchController {
  const { session } = options;
  let scopeConversationId = $state<string | null>(null);
  let paneMounted = $state(false);
  let jumpTarget = $state.raw<SearchJumpTarget | null>(null);
  let jumpNonce = 0;
  let loading = $state(false);
  let loadingMore = $state(false);
  let hasSearched = $state(false);
  let error = $state("");
  let retentionDays = $state(30);
  let controller: AbortController | null = null;
  let lastSnapshot: Snapshot | null = null;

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
  const highlightTerms = $derived(
    inMatchedConversation ? splitSearchTerms(session.search.query) : [],
  );
  const activeConversationId = $derived(
    session.search.scope === "conversation"
      ? (scopeConversationId ?? options.conversationId())
      : session.search.conversationFilter,
  );

  function buildInput(before: string | null): MessageSearchInput | null {
    const query = session.search.query.trim();
    const conversationId = activeConversationId;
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
      before,
      limit: 25,
    };
  }

  function abortCurrent(): void {
    controller?.abort();
    controller = null;
  }

  async function runSearch(append = false, silent = false): Promise<void> {
    const before = append ? session.search.nextBefore : null;
    if (append && (!before || loadingMore || loading)) return;
    const input = buildInput(before);
    if (!input) {
      abortCurrent();
      loading = false;
      loadingMore = false;
      hasSearched = false;
      error = "";
      session.search.hits = [];
      session.search.nextBefore = null;
      session.search.selectedIndex = -1;
      session.search.unsearchableChannels = [];
      session.search.unsearchableChannelsTruncated = false;
      session.search.missingTextCount = 0;
      return;
    }

    abortCurrent();
    const nextController = new AbortController();
    controller = nextController;
    if (!silent) {
      if (append) loadingMore = true;
      else loading = true;
    }
    if (!append) error = "";

    const previousSelectedId = selectedHit?.message.id ?? null;
    try {
      const page = await searchMessages(input, nextController.signal);
      if (nextController.signal.aborted) return;
      retentionDays = page.retention_days;
      const merged = append ? [...hits, ...page.hits] : page.hits;
      session.search.hits = merged;
      session.search.nextBefore = page.next_before;
      session.search.unsearchableChannels =
        page.unsearchable_channels.map(channelDisplayName);
      session.search.unsearchableChannelsTruncated =
        page.unsearchable_channels_truncated;
      session.search.missingTextCount = page.missing_text_count;
      hasSearched = true;
      error = "";
      if (previousSelectedId) {
        const nextIndex = merged.findIndex(
          (item) => item.message.id === previousSelectedId,
        );
        session.search.selectedIndex = nextIndex;
      } else if (!append) {
        session.search.selectedIndex = -1;
      }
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
      if (controller === nextController) controller = null;
      loading = false;
      loadingMore = false;
    }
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

  function openMatch(conversationId: string, messageId: string): void {
    session.search.openedFromSearch = true;
    jumpNonce += 1;
    jumpTarget = { conversationId, messageId, nonce: jumpNonce };
    if (options.conversationId() !== conversationId) {
      options.onvisit(`/messages/${conversationId}`);
    }
  }

  function selectHit(index: number): void {
    const hit = hits[index];
    if (!hit) return;
    session.search.selectedIndex = index;
    openMatch(hit.conversation_id, hit.message.id);
  }

  function clear(): void {
    abortCurrent();
    session.search = createSearchState();
    scopeConversationId = null;
    jumpTarget = null;
    loading = false;
    loadingMore = false;
    hasSearched = false;
    error = "";
  }

  function noteChanged(): void {
    if (hasSearched || hits.length > 0) {
      void runSearch(false, true);
    }
  }

  // Re-check stored search hits when live updates arrive so deleted text never stays on screen.
  $effect(() => {
    const current = options.snapshot();
    if (current && lastSnapshot && current !== lastSnapshot) {
      untrack(() => {
        if (hasSearched || hits.length > 0) void runSearch(false, true);
      });
    }
    lastSnapshot = current;
  });

  $effect(() => () => abortCurrent());

  return {
    get session() {
      return session;
    },
    get scopeConversationId() {
      return scopeConversationId;
    },
    get hits() {
      return hits;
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
    get activeConversationId() {
      return activeConversationId;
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
      return paneMounted && session.search.open;
    },
    setPaneMounted(mounted) {
      paneMounted = mounted;
    },
    openAll() {
      session.search.open = true;
      session.search.scope = "all";
      session.search.openedFromSearch = false;
    },
    openInThread() {
      const activeId = options.conversationId();
      if (activeId) scopeConversationId = activeId;
      session.search.open = true;
      session.search.scope = activeId ? "conversation" : "all";
      session.search.openedFromSearch = false;
      ensurePaneVisible();
    },
    backToResults() {
      session.search.open = true;
      ensurePaneVisible();
    },
    close() {
      abortCurrent();
      session.search.open = false;
      void tick().then(() => {
        document.getElementById("messages-search-open")?.focus();
      });
    },
    reset() {
      abortCurrent();
      const keepScope = session.search.scope;
      session.search = {
        ...createSearchState(),
        open: true,
        scope: keepScope,
      };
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
    openMatch,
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
