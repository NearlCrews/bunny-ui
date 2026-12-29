import type {
  AccessKey,
  Publication,
  PublicationInput,
  PublicationSaveInput,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  AccessKey,
  Publication,
} from "../../../../contracts/foundation-client/types.gen";

const path = (id: string): string => `/publications/${encodeURIComponent(id)}`;
const TOKEN = "/integrations/tailscale";

export const publicationsApi = {
  list: (signal?: AbortSignal) =>
    request<Publication[]>("/publications", { signal }),
  create: (body: PublicationInput, key: string) =>
    request<Publication>("/publications", write("POST", body, key)),
  save: (id: string, body: PublicationSaveInput, key: string) =>
    request<Publication>(path(id), write("PUT", body, key)),
  remove: (
    id: string,
    revision: number,
    acceptUnproven: boolean,
    key: string,
  ) =>
    request<void>(
      `${path(id)}?revision=${revision}&accept_unproven=${acceptUnproven}`,
      write("DELETE", undefined, key),
    ),
  token: (signal?: AbortSignal) => request<AccessKey>(TOKEN, { signal }),
  storeToken: (body: { key: string; revision: number }, key: string) =>
    request<AccessKey>(TOKEN, write("PUT", body, key)),
  deleteToken: (revision: number, key: string) =>
    request<AccessKey>(
      `${TOKEN}?revision=${revision}`,
      write("DELETE", undefined, key),
    ),
};
