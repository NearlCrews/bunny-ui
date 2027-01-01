import type {
  Conversation,
  Message,
  MessageSenders,
} from "../../shared/messages-api";
import type { SendAttempt } from "./draft";
import type { ThreadState } from "./thread";

/** Bridge for search context stepping, populated by W3 SearchPane and ThreadTopStrips. */
export interface SearchBridge {
  readonly active: boolean;
  readonly highlightTerms: readonly string[];
  readonly selectedMessageId: string | null;
  readonly openedFromSearch: boolean;
  readonly canStepPrev: boolean;
  readonly canStepNext: boolean;
  readonly matchLabel: string;
  openInThread(): void;
  backToResults(): void;
  stepPrev(): void;
  stepNext(): void;
}

/** Stable seam for W1, W2, and W3 to share thread loading, paging, and mutation state. */
export interface ThreadStore {
  readonly conversationId: string;
  readonly state: ThreadState | null;
  readonly conversation: Conversation | null;
  readonly senders: MessageSenders | null;
  readonly missing: boolean;
  readonly error: string;
  readonly status: string;
  readonly earlier: boolean;
  readonly newer: boolean;
  readonly loadingAround: boolean;
  readonly readBefore: number | null;
  readonly firstNew: string | undefined;
  readonly atEnd: boolean;
  readonly endVisible: boolean;
  readonly waiting: number;
  readonly shown: readonly Message[];
  readonly tapbacks: ReadonlyMap<string, Message[]>;
  readonly byId: ReadonlyMap<string, Message>;
  readonly reactionPending: Readonly<Record<string, true>>;
  readonly cancelPending: Readonly<Record<string, true>>;
  readonly reactionErrors: Readonly<Record<string, string>>;
  readonly highlightedId: string | null;
  setRegion(element: HTMLDivElement | undefined): void;
  setEndMarker(element: HTMLSpanElement | undefined): void;
  setAtEnd(value: boolean): void;
  noteMoved(): void;
  stay(): void;
  follow(): Promise<void>;
  reload(deleted?: boolean): void;
  refreshBackground(): void;
  loadEarlier(): Promise<void>;
  loadNewer(): Promise<void>;
  loadAround(messageId: string): Promise<boolean>;
  loadLatest(): Promise<void>;
  markRead(force?: boolean): void;
  send(
    text: string,
    replyTo: string | null,
    tapback: boolean,
    attempt: SendAttempt,
  ): Promise<void>;
  react(message: Message, emoji: string, sourceId: string): Promise<boolean>;
  cancel(commandId: string): Promise<boolean>;
  deleteMessage(target: Message, key: string): Promise<boolean>;
  jumpTo(messageId: string): Promise<boolean>;
  isReacting(messageId: string, emoji?: string): boolean;
  isCanceling(commandId: string): boolean;
  reactionError(messageId: string): string;
  clearReactionError(messageId: string): void;
  setConversation(next: Conversation): void;
  setStatus(text: string): void;
  dispose(): void;
}
