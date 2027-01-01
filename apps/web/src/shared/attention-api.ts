import type { Attention } from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  Attention,
  AttentionItem,
} from "../../../../contracts/foundation-client/types.gen";

export const attentionApi = {
  attention: (signal?: AbortSignal) =>
    request<Attention>("/attention", { signal }),
  acknowledge: (id: string, key: string) =>
    request<Attention>(
      `/attention/${encodeURIComponent(id)}/acknowledge`,
      write("POST", undefined, key),
    ),
};
