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

/** Apply a content/target edit to a draft, starting a fresh idempotency key on the next send. */
export const editDraft = (
  draft: MessageDraft,
  changes: Partial<MessageDraft>,
): MessageDraft => ({
  ...draft,
  attempt: null,
  ...changes,
});

/** Dismiss a retry banner without discarding an in-flight or lost-answer idempotency key. */
export const dismissRetryNotice = (draft: MessageDraft): MessageDraft => ({
  ...draft,
  retryMode: null,
});

/** Reuse a lost-answer attempt key when present, or allocate a new attempt for this send. */
export const resolveSendAttempt = (
  draft: MessageDraft,
  epoch: string,
): SendAttempt => draft.attempt ?? newAttempt(draft.sourceId, epoch);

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
