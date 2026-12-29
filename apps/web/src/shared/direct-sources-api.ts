import type {
  DirectSource,
  DirectSourceInput,
  SourceMutation,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  DirectSettings,
  DirectSource,
  DirectSourceInput,
  SourceHealth,
} from "../../../../contracts/foundation-client/types.gen";

export const directSourcesApi = {
  sources: (signal?: AbortSignal) =>
    request<DirectSource[]>("/direct/sources", { signal }),
  create: (body: DirectSourceInput, key: string, signal?: AbortSignal) =>
    request<SourceMutation>(
      "/direct/sources",
      write("POST", body, key, signal),
    ),
  update: (
    id: string,
    body: DirectSourceInput,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<SourceMutation>(
      `/direct/sources/${encodeURIComponent(id)}`,
      write("PUT", body, key, signal),
    ),
};
