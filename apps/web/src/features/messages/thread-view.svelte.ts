import { getContext, setContext } from "svelte";
import type { Message } from "../../shared/messages-api";
import { findExchanges } from "./chains";

const THREAD_VIEW = Symbol("messages-thread-view");

export interface ThreadView {
  readonly activeChainId: string | null;
  readonly chainFocused: boolean;
  readonly returnFromId: string | null;
  setChain(rootId: string | null): void;
  visible(messages: readonly Message[]): readonly Message[];
  noteJumpFrom(replyId: string): void;
  clearReturn(): void;
}

export function provideThreadView(): ThreadView {
  let activeChainId = $state<string | null>(null);
  let returnFromId = $state<string | null>(null);

  const view: ThreadView = {
    get activeChainId() {
      return activeChainId;
    },
    get chainFocused() {
      return activeChainId !== null;
    },
    get returnFromId() {
      return returnFromId;
    },
    setChain(rootId) {
      activeChainId = rootId;
    },
    visible(messages) {
      if (!activeChainId) return messages;
      return findExchanges(messages).get(activeChainId) ?? messages;
    },
    noteJumpFrom(replyId) {
      returnFromId = replyId;
    },
    clearReturn() {
      returnFromId = null;
    },
  };

  setContext(THREAD_VIEW, view);
  return view;
}

export function useThreadView(): ThreadView | undefined {
  return getContext<ThreadView | undefined>(THREAD_VIEW);
}
