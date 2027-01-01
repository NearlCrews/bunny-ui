import { tick } from "svelte";
import type { Conversation, Message } from "../../shared/messages-api";
import type { Snapshot } from "../../shared/types";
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
  readonly changeRevision: number;
  setPaneMounted(mounted: boolean): void;
  openAll(): void;
  close(): void;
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
  let changeRevision = $state(0);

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

  return {
    get session() {
      return session;
    },
    get scopeConversationId() {
      return scopeConversationId;
    },
    get changeRevision() {
      return changeRevision;
    },
    get active() {
      return false;
    },
    get highlightTerms() {
      return [];
    },
    get selectedMessageId() {
      return null;
    },
    get openedFromSearch() {
      return session.search.openedFromSearch;
    },
    get canStepPrev() {
      return false;
    },
    get canStepNext() {
      return false;
    },
    get matchLabel() {
      return "";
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
      session.search.open = false;
      void tick().then(() => {
        document.getElementById("messages-search-open")?.focus();
      });
    },
    openMatch(conversationId, messageId) {
      session.search.openedFromSearch = true;
      jumpNonce += 1;
      jumpTarget = { conversationId, messageId, nonce: jumpNonce };
      if (options.conversationId() !== conversationId) {
        options.onvisit(`/messages/${conversationId}`);
      }
    },
    stepPrev() {},
    stepNext() {},
    clearJump(nonce) {
      if (jumpTarget?.nonce === nonce) jumpTarget = null;
    },
    pruneDeleted(_messages: readonly Message[]) {},
    clear() {
      session.search = createSearchState();
      scopeConversationId = null;
      jumpTarget = null;
    },
    noteChanged() {
      changeRevision += 1;
    },
  };
}
