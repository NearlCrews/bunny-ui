import {
  type DecodingForm,
  type MessageDrafts,
  type NewConversationForm,
  newConversationForm,
  newDecodingForm,
  type SendAttempt,
} from "./draft";

export type ListFilter = "all" | "unread" | "foryou" | "direct";
export type SearchScope = "all" | "conversation";
export type SearchDateRange = "30d" | "7d" | "1d";

export interface MessageSearchState {
  open: boolean;
  scope: SearchScope;
  /** The conversation that the scope names, also after another one was opened. */
  scopeConversationId: string | null;
  query: string;
  senderId: string | null;
  senderEntry: string;
  conversationFilter: string | null;
  conversationEntry: string;
  days: SearchDateRange;
  hits: unknown[];
  nextBefore: string | null;
  selectedIndex: number;
  unsearchableChannels: string[];
  unsearchableChannelsTruncated: boolean;
  missingTextCount: number;
  openedFromSearch: boolean;
}

export interface MessageSessionState {
  drafts: MessageDrafts;
  opening: NewConversationForm;
  reactions: Record<string, SendAttempt>;
  decoding: DecodingForm;
  scrollTops: Record<string, number>;
  listFilter: ListFilter;
  search: MessageSearchState;
}

/** Held in Shell as an opaque ref so Messages session code stays out of the initial download. */
export interface MessageSessionHolder {
  current: MessageSessionState | null;
}

export const createSearchState = (): MessageSearchState => ({
  open: false,
  scope: "all",
  scopeConversationId: null,
  query: "",
  senderId: null,
  senderEntry: "",
  conversationFilter: null,
  conversationEntry: "",
  days: "30d",
  hits: [],
  nextBefore: null,
  selectedIndex: -1,
  unsearchableChannels: [],
  unsearchableChannelsTruncated: false,
  missingTextCount: 0,
  openedFromSearch: false,
});

export const createMessageSession = (): MessageSessionState => ({
  drafts: {},
  opening: newConversationForm(),
  reactions: {},
  decoding: newDecodingForm(),
  scrollTops: {},
  listFilter: "all",
  search: createSearchState(),
});

export function ensureMessageSession(
  holder: MessageSessionHolder,
): MessageSessionState {
  if (!holder.current) holder.current = createMessageSession();
  return holder.current;
}
