/** The radio, restore epoch, and key of one submission. Exact retries keep all three. */
export interface SendAttempt {
  sourceId: string;
  epoch: string;
  key: string;
}

export const newAttempt = (sourceId: string, epoch: string): SendAttempt => ({
  sourceId,
  epoch,
  key: crypto.randomUUID(),
});

/** The message being answered by a draft, with enough text for a quiet preview. */
export interface ReplyTarget {
  id: string;
  name: string;
  snippet: string;
  textState?: string;
}

export type RetryMode = "safe" | "duplicate" | null;

/** One unsent message. The application keeps it until it leaves or the person signs out. */
export interface MessageDraft {
  text: string;
  sourceId: string;
  replyTo: ReplyTarget | null;
  retryMode: RetryMode;
  attempt: SendAttempt | null;
}

export type MessageDrafts = Record<string, MessageDraft>;

export const emptyDraft = (): MessageDraft => ({
  text: "",
  sourceId: "",
  replyTo: null,
  retryMode: null,
  attempt: null,
});

/** What a person chose for a new direct message. */
export const newConversationForm = () => ({
  expanded: false,
  sourceId: "",
  entry: "",
});
export type NewConversationForm = ReturnType<typeof newConversationForm>;

/** Which stored packets to decode again. */
export const newDecodingForm = () => ({ open: false, channelId: "", days: 30 });
export type DecodingForm = ReturnType<typeof newDecodingForm>;

/** The forms of the list. The application keeps them, as it keeps the drafts. */
export const newListForms = () => ({
  opening: newConversationForm(),
  reactions: {} as Record<string, SendAttempt>,
  decoding: newDecodingForm(),
});
export type ListForms = ReturnType<typeof newListForms>;
