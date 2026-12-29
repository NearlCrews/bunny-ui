/** One unsent message. The application keeps it until it leaves or the person signs out. */
export interface MessageDraft {
  text: string;
  sourceId: string;
  replyTo: { id: string; name: string } | null;
  /** The request key of an attempt whose result is not known, or an empty string. */
  key: string;
}

export type MessageDrafts = Record<string, MessageDraft>;

export const emptyDraft = (): MessageDraft => ({
  text: "",
  sourceId: "",
  replyTo: null,
  key: "",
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
  decoding: newDecodingForm(),
});
export type ListForms = ReturnType<typeof newListForms>;
