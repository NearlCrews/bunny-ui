import type {
  WebName,
  WebNameInput,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type { WebName } from "../../../../contracts/foundation-client/types.gen";

const PATH = "/web-name";

export const webNameApi = {
  state: () => request<WebName>(PATH),
  // The revision refuses a repeated change, so each request has a new key.
  save: (body: WebNameInput) =>
    request<WebName>(PATH, write("PUT", body, crypto.randomUUID())),
  remove: (revision: number) =>
    request<WebName>(
      `${PATH}?revision=${revision}`,
      write("DELETE", undefined, crypto.randomUUID()),
    ),
};
