import type {
  UpdateSettingsInput,
  UpdateState,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  Block,
  UpdateSettingsInput,
  UpdateState,
} from "../../../../contracts/foundation-client/types.gen";

export const updatesApi = {
  state: (signal?: AbortSignal) =>
    request<UpdateState | null>("/updates", { signal }),
  /** A page that gets no answer reads the state again, so a request is never repeated. */
  start: (version: string) =>
    request<UpdateState>(
      "/updates/start",
      write("POST", { version }, crypto.randomUUID()),
    ),
  save: (settings: UpdateSettingsInput) =>
    request<UpdateState>(
      "/updates/settings",
      write("PUT", settings, crypto.randomUUID()),
    ),
};
