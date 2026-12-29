import type {
  Command,
  CommandControl,
  CommandPage,
  CommandPauseInput,
  CommandState,
  CommandSubmitInput,
  NodeCommandCapabilities,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";
import { commandCapabilities } from "./command-reach";

export type {
  Command,
  CommandControl,
  CommandPage,
  CommandPauseInput,
  CommandState,
  CommandSubmitInput,
  NodeCommandCapabilities,
};

export const commandApi = {
  control: (signal?: AbortSignal) =>
    request<CommandControl>("/commands/control", { signal }),
  setControl: (body: CommandPauseInput, key: string, signal?: AbortSignal) =>
    request<CommandControl>(
      "/commands/control",
      write("PUT", body, key, signal),
    ),
  capabilities: commandCapabilities,
  page: (node: string, after?: string, signal?: AbortSignal) =>
    request<CommandPage>(
      `/commands?${new URLSearchParams({ node_id: node, limit: "20", ...(after ? { after } : {}) })}`,
      { signal },
    ),
  get: (id: string, signal?: AbortSignal) =>
    request<Command>(`/commands/${encodeURIComponent(id)}`, { signal }),
  submit: (body: CommandSubmitInput, key: string, signal?: AbortSignal) =>
    request<Command>("/commands", write("POST", body, key, signal)),
  cancel: (id: string, key: string, signal?: AbortSignal) =>
    request<Command>(
      `/commands/${encodeURIComponent(id)}/cancel`,
      write("POST", undefined, key, signal),
    ),
};
