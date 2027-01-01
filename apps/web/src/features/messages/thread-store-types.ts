import type {
  Conversation,
  Message,
  MessageReaction,
  MessageSenders,
} from "../../shared/messages-api";
import type { SendAttempt } from "./draft";
import type { ThreadState } from "./thread";

export interface SearchJumpTarget {
  readonly conversationId: string;
  readonly messageId: string;
  readonly nonce: number;
}

/** Bridge for search context stepping between the search pane and open conversation. */
export interface SearchBridge {
  readonly active: boolean;
  readonly highlightTerms: readonly string[];
  readonly selectedMessageId: string | null;
  readonly openedFromSearch: boolean;
  readonly canStepPrev: boolean;
  readonly canStepNext: boolean;
  readonly matchLabel: string;
  readonly jumpTarget?: SearchJumpTarget | null;
  readonly paneVisible?: boolean;
  openInThread(): void;
  backToResults(): void;
  stepPrev(): void;
  stepNext(): void;
  clearJump?(nonce: number): void;
}

/** Per-thread permissions, sending info, and row actions shared by every row in a conversation. */
export interface MessageContext {
  readonly canAct: boolean;
  readonly canDelete: boolean;
  readonly sending?: boolean;
  readonly radioName?: string;
  readonly overMqtt?: boolean;
  readonly onreply?: (message: Message) => void;
  readonly onreact?: (message: Message, emoji: string) => Promise<boolean>;
  readonly oncancel?: (commandId: string) => Promise<boolean>;
  readonly ondelete?: (target: MessageReaction) => void;
}

/** Stable seam for W1, W2, and W3 to share thread loading, paging, and mutation state. */
export interface ThreadStore {
  readonly state: ThreadState | null;
  readonly conversation: Conversation | null;
  readonly senders: MessageSenders | null;
  readonly missing: boolean;
  readonly error: string;
  readonly status: string;
  readonly earlier: boolean;
  readonly newer: boolean;
  readonly firstNew: string | undefined;
  readonly atEnd: boolean;
  readonly endVisible: boolean;
  readonly waiting: number;
  readonly shown: readonly Message[];
  readonly byId: ReadonlyMap<string, Message>;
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
  markRead(force?: boolean): void;
  /** Count the oldest reply that waits for this person as reviewed. */
  reviewReply(): Promise<void>;
  send(
    text: string,
    replyTo: string | null,
    tapback: boolean,
    attempt: SendAttempt,
  ): Promise<void>;
  react(message: Message, emoji: string, sourceId: string): Promise<boolean>;
  cancel(commandId: string): Promise<boolean>;
  deleteMessage(target: MessageReaction, key: string): Promise<boolean>;
  jumpTo(messageId: string): Promise<boolean>;
  isReacting(messageId: string, emoji: string): boolean;
  isCanceling(commandId: string): boolean;
  reactionError(messageId: string): string;
  fail(failure: unknown): string;
  setConversation(next: Conversation): void;
  setStatus(text: string): void;
  dispose(): void;
}
