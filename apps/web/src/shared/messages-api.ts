import type {
  Command,
  Conversation,
  ConversationList,
  DecodingJob,
  DecodingJobs,
  MarkAllReadInput,
  MarkAllReadResult,
  Message,
  MessagePage,
  MessagePolicy,
  MessageRetention,
  MessageSenders,
  ReadPosition,
  SendInput,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  Conversation,
  ConversationList,
  DecodingJob,
  DeliveryEvidence,
  DeliveryState,
  MarkAllReadInput,
  MarkAllReadResult,
  Message,
  MessageDelivery,
  MessageNode,
  MessagePage,
  MessagePolicy,
  MessagePreview,
  MessageRadio,
  MessageReaction,
  MessageRetention,
  MessageSender,
  MessageSenders,
  ReadPosition,
  RepliesToYou,
} from "../../../../contracts/foundation-client/types.gen";

export interface ConversationListOptions {
  before?: string | null;
  limit?: number;
}

export interface MessagePageOptions {
  before?: string | null;
  after?: string | null;
  around?: string | null;
  anchor?: "unread" | null;
  limit?: number;
}

const conversationPath = (id: string): string =>
  `/conversations/${encodeURIComponent(id)}`;
const jobPath = (id: string): string =>
  `/decoding-jobs/${encodeURIComponent(id)}`;

export const messagesApi = {
  conversations: (options?: ConversationListOptions, signal?: AbortSignal) => {
    const params = new URLSearchParams({
      ...(options?.before ? { before: options.before } : {}),
      ...(options?.limit ? { limit: String(options.limit) } : {}),
    });
    const suffix = params.size ? `?${params}` : "";
    return request<ConversationList>(`/conversations${suffix}`, { signal });
  },
  markAllRead: (input: MarkAllReadInput = {}) =>
    request<MarkAllReadResult>("/conversations/read", write("PUT", input)),
  open: (source_id: string, node_id: string) =>
    request<Conversation>(
      "/conversations",
      write("POST", { source_id, node_id }),
    ),
  page: (
    id: string,
    options?: string | MessagePageOptions | null,
    signal?: AbortSignal,
  ) => {
    const query: MessagePageOptions =
      typeof options === "string" ? { before: options } : (options ?? {});
    const params = new URLSearchParams({
      limit: String(query.limit ?? 50),
      reactions: "attached",
      ...(query.before ? { before: query.before } : {}),
      ...(query.after ? { after: query.after } : {}),
      ...(query.around ? { around: query.around } : {}),
      ...(query.anchor ? { anchor: query.anchor } : {}),
    });
    return request<MessagePage>(`${conversationPath(id)}/messages?${params}`, {
      signal,
    });
  },
  senders: (id: string, signal?: AbortSignal) =>
    request<MessageSenders>(`${conversationPath(id)}/senders`, { signal }),
  send: (id: string, body: SendInput, key: string) =>
    request<Message>(
      `${conversationPath(id)}/messages`,
      write("POST", body, key),
    ),
  cancel: (commandId: string, key: string) =>
    request<Command>(
      `/commands/${encodeURIComponent(commandId)}/cancel`,
      write("POST", undefined, key),
    ),
  /** Reading does not review the replies to this person, so they have their own position. */
  read: (id: string, sequence: number, reviewed?: number) =>
    request<ReadPosition>(
      `${conversationPath(id)}/read`,
      write("PUT", { sequence, reviewed_sequence: reviewed }),
    ),
  storeChannel: (
    id: string,
    revision: number,
    stores_text: boolean,
    key: string,
  ) =>
    request<Conversation>(
      `${conversationPath(id)}/storage`,
      write("PUT", { revision, stores_text }, key),
    ),
  storeDirect: (
    networkId: string,
    revision: number,
    store_direct: boolean,
    key: string,
  ) =>
    request<MessagePolicy>(
      `/message-policies/${encodeURIComponent(networkId)}`,
      write("PUT", { revision, store_direct }, key),
    ),
  deleteMessage: (id: string, key: string) =>
    request<void>(
      `/messages/${encodeURIComponent(id)}/text`,
      write("DELETE", undefined, key),
    ),
  deleteConversation: (id: string, key: string) =>
    request<void>(
      `${conversationPath(id)}/text`,
      write("DELETE", undefined, key),
    ),
  deleteAll: (key: string) =>
    request<void>("/message-text", write("DELETE", undefined, key)),
  retention: (signal?: AbortSignal) =>
    request<MessageRetention>("/message-retention", { signal }),
  storeRetention: (days: number, revision: number, key: string) =>
    request<MessageRetention>(
      "/message-retention",
      write("PUT", { days, revision }, key),
    ),
  jobs: (signal?: AbortSignal) =>
    request<DecodingJobs>("/decoding-jobs", { signal }),
  decode: (channel_id: string, since: Date, until: Date, key: string) =>
    request<DecodingJob>(
      "/decoding-jobs",
      write("POST", { channel_id, since, until }, key),
    ),
  stopJob: (id: string) =>
    request<DecodingJob>(`${jobPath(id)}/stop`, write("POST")),
  continueJob: (id: string) =>
    request<DecodingJob>(`${jobPath(id)}/continue`, write("POST")),
};
