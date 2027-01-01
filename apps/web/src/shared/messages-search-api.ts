import type {
  MessageSearchHit,
  MessageSearchInput,
  MessageSearchPage,
  UnsearchableChannel,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  MessageSearchHit,
  MessageSearchInput,
  MessageSearchPage,
  UnsearchableChannel,
};

/** Local text search over saved messages. Parameters stay in the POST body, never the URL. */
export function searchMessages(
  input: MessageSearchInput,
  signal?: AbortSignal,
): Promise<MessageSearchPage> {
  return request<MessageSearchPage>(
    "/messages/search",
    write("POST", input, undefined, signal),
  );
}
