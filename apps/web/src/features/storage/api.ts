import { request, write } from "../../shared/api";
import type {
  StorageConfiguration,
  StoragePolicyUpdate,
  StorageStatus,
  SummaryPage,
  SummaryQueryParams,
} from "./contracts";
import { familyUsesScope } from "./format";

export function buildSummaryQuery(params: SummaryQueryParams): URLSearchParams {
  const query = new URLSearchParams({
    grain: params.grain,
    since: params.since,
    until: params.until,
  });
  if (familyUsesScope(params.family)) {
    query.set("scope", params.scope ?? "all");
  }
  if (params.limit !== undefined) {
    query.set("limit", String(params.limit));
  }
  if (params.page_cursor) {
    query.set("page_cursor", params.page_cursor);
  }
  return query;
}

export const storageApi = {
  status: (signal?: AbortSignal) =>
    request<StorageStatus>("/storage/status", { signal }),
  policy: (signal?: AbortSignal) =>
    request<StorageConfiguration>("/storage/policy", { signal }),
  updatePolicy: (
    body: StoragePolicyUpdate,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<StorageConfiguration>(
      "/storage/policy",
      write("PATCH", body, key, signal),
    ),
  summary: (params: SummaryQueryParams, signal?: AbortSignal) => {
    const query = buildSummaryQuery(params);
    return request<SummaryPage>(
      `/statistics/${encodeURIComponent(params.family)}?${query}`,
      { signal },
    );
  },
};
