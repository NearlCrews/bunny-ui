import type {
  VirtualNode,
  VirtualNodeInput,
  VirtualNodeSaveInput,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  VirtualNode,
  VirtualNodeInput,
  VirtualNodeStatus,
} from "../../../../contracts/foundation-client/types.gen";

const path = (id: string): string => `/virtual-nodes/${encodeURIComponent(id)}`;

export const virtualNodesApi = {
  list: (signal?: AbortSignal) =>
    request<VirtualNode[]>("/virtual-nodes", { signal }),
  create: (body: VirtualNodeInput, key: string) =>
    request<VirtualNode>("/virtual-nodes", write("POST", body, key)),
  save: (id: string, body: VirtualNodeSaveInput, key: string) =>
    request<VirtualNode>(path(id), write("PUT", body, key)),
  remove: (id: string, revision: number, key: string) =>
    request<void>(
      `${path(id)}?revision=${revision}`,
      write("DELETE", undefined, key),
    ),
  allowSettings: (
    id: string,
    body: { allowed: boolean; revision: number },
    key: string,
  ) =>
    request<VirtualNode>(`${path(id)}/administration`, write("PUT", body, key)),
};
