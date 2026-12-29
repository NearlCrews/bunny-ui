import type { NodeCommandCapabilities } from "../../../../contracts/foundation-client/types.gen";
import { request } from "./api";

/** What this account can ask a radio, and which way a request goes. */
export const commandCapabilities = (node: string, signal?: AbortSignal) =>
  request<NodeCommandCapabilities>(
    `/nodes/${encodeURIComponent(node)}/commands/capabilities`,
    { signal },
  );
