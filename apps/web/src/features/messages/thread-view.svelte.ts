import { getContext, setContext } from "svelte";
import type { Message } from "../../shared/messages-api";

const THREAD_VIEW = Symbol("messages-thread-view");

export type ChainFilter = (
  messages: readonly Message[],
  chainId: string,
) => readonly Message[];

export interface ThreadView {
  readonly activeChainId: string | null;
  readonly chainFocused: boolean;
  readonly returnFromId: string | null;
  setChain(rootId: string | null): void;
  setFilter(filter: ChainFilter | null): void;
  visible(messages: readonly Message[]): readonly Message[];
  noteJumpFrom(replyId: string): void;
  clearReturn(): void;
}

export function provideThreadView(): ThreadView {
  let activeChainId = $state<string | null>(null);
  let returnFromId = $state<string | null>(null);
  let filterFn: ChainFilter | null = null;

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
    setFilter(filter) {
      filterFn = filter;
    },
    visible(messages) {
      if (!activeChainId || !filterFn) return messages;
      return filterFn(messages, activeChainId);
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
