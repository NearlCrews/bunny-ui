import type {
  MeshCoreSource,
  MeshCoreSourceInput,
  SourceMutation,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  MeshCoreSettings,
  MeshCoreSource,
  MeshCoreSourceInput,
  SourceHealth,
} from "../../../../contracts/foundation-client/types.gen";

export const meshcoreSourcesApi = {
  sources: (signal?: AbortSignal) =>
    request<MeshCoreSource[]>("/meshcore/sources", { signal }),
  create: (body: MeshCoreSourceInput, key: string, signal?: AbortSignal) =>
    request<SourceMutation>(
      "/meshcore/sources",
      write("POST", body, key, signal),
    ),
  update: (
    id: string,
    body: MeshCoreSourceInput,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<SourceMutation>(
      `/meshcore/sources/${encodeURIComponent(id)}`,
      write("PUT", body, key, signal),
    ),
};
