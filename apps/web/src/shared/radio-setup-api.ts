import type {
  ConnectInput,
  FoundRadio,
  RadioAddressInput,
  RadioCheck,
  RadioConnection,
  RadioSearch,
  WatchInputWritable,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  FoundRadio,
  RadioAddressInput,
  RadioCheck,
  RadioSearch,
  WatchInputWritable,
};

const ROOT = "/radio-setup";
const checkPath = (id: string): string =>
  `${ROOT}/checks/${encodeURIComponent(id)}`;

export const radioSetupApi = {
  search: (transport: RadioSearch["transport"], signal?: AbortSignal) =>
    request<RadioSearch>(`${ROOT}/searches`, {
      ...write("POST", { transport }),
      signal,
    }),
  begin: (address: RadioAddressInput, key: string) =>
    request<RadioCheck>(`${ROOT}/checks`, write("POST", address, key)),
  check: (id: string, signal?: AbortSignal) =>
    request<RadioCheck>(checkPath(id), { signal }),
  enterCode: (id: string, code: string) =>
    request<RadioCheck>(`${checkPath(id)}/code`, write("PUT", { code })),
  cancel: (id: string) =>
    request<RadioCheck>(checkPath(id), { method: "DELETE" }),
  connect: (id: string, body: ConnectInput) =>
    request<RadioConnection>(`${checkPath(id)}/connection`, write("PUT", body)),
  watch: (body: WatchInputWritable, key: string) =>
    request<RadioConnection>(`${ROOT}/internet`, write("POST", body, key)),
};
