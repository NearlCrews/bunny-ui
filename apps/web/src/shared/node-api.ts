import type {
  NodeData,
  PositionOverrideInput,
  WorkReceipt,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  NodeData,
  PositionOverrideInput,
} from "../../../../contracts/foundation-client/types.gen";

export const nodeApi = {
  data: (id: string, signal?: AbortSignal) =>
    request<NodeData>(`/nodes/${encodeURIComponent(id)}/data`, { signal }),
  setPosition: (
    id: string,
    body: PositionOverrideInput,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<WorkReceipt>(
      `/nodes/${encodeURIComponent(id)}/position-override`,
      write("PUT", body, key, signal),
    ),
  clearPosition: (id: string, key: string, signal?: AbortSignal) =>
    request<WorkReceipt>(
      `/nodes/${encodeURIComponent(id)}/position-override`,
      write("DELETE", undefined, key, signal),
    ),
};
