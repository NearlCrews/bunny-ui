import type {
  IdentityCandidatePage,
  IdentityHistoryPage,
  IdentityKeyInput,
  IdentityKeyView,
  IdentityLinkCandidate,
  IdentityLinkPage,
  IdentityLinkView,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  IdentityKeyInput,
  IdentityKeyView,
  IdentityLinkCandidate,
  IdentityLinkView,
};

const nodePath = (id: string) => `/nodes/${encodeURIComponent(id)}/identity`;

export const identityApi = {
  key: (id: string, signal?: AbortSignal) =>
    request<IdentityKeyView>(nodePath(id), { signal }),
  pin: (
    id: string,
    body: IdentityKeyInput,
    key: string,
    signal?: AbortSignal,
  ) => request<IdentityKeyView>(nodePath(id), write("PUT", body, key, signal)),
  history: (id: string, after?: string, signal?: AbortSignal) =>
    request<IdentityHistoryPage>(
      `${nodePath(id)}/history?${new URLSearchParams({ limit: "50", ...(after ? { after } : {}) })}`,
      { signal },
    ),
  links: (id: string, after?: string, signal?: AbortSignal, active?: boolean) =>
    request<IdentityLinkPage>(
      `${nodePath(id)}/links?${new URLSearchParams({ limit: "50", ...(after ? { after } : {}), ...(active === undefined ? {} : { active: String(active) }) })}`,
      { signal },
    ),
  candidates: (id: string, search = "", after?: string, signal?: AbortSignal) =>
    request<IdentityCandidatePage>(
      `${nodePath(id)}/link-candidates?${new URLSearchParams({ limit: "50", search, ...(after ? { after } : {}) })}`,
      { signal },
    ),
  link: (members: string[], key: string, signal?: AbortSignal) =>
    request<IdentityLinkView>(
      "/identity-links",
      write("POST", { members }, key, signal),
    ),
  unlink: (id: string, revision: number, key: string, signal?: AbortSignal) =>
    request<IdentityLinkView>(
      `/identity-links/${encodeURIComponent(id)}/unlink`,
      write("POST", { revision }, key, signal),
    ),
};
