import {
  ApiError,
  isPermissionDenied,
  notifyPermissionDenied,
  notifyUnauthorized,
} from "../../shared/api";
import type { ExportFormat, ExportKind, ExportQueryParams } from "./contracts";
import { DEFAULT_PAGE_LIMIT, familyUsesScope, MAX_PAGE_LIMIT } from "./format";

export interface ExportPageResult {
  filename: string;
  kind: ExportKind;
  format: ExportFormat;
  bytes: number;
  nextCursor: string | null;
  dataCursor: string | null;
  changedSinceStart: boolean;
}

export interface ExportDownloadDependencies {
  fetchImpl?: typeof fetch;
  triggerDownload?: (blob: Blob, filename: string) => void;
}

export function fixedExportFilename(
  kind: ExportKind,
  format: ExportFormat,
): string {
  return `bunny-ui-${kind}.${format}`;
}

export function clampExportLimit(limit: number): number {
  if (!Number.isFinite(limit)) return DEFAULT_PAGE_LIMIT;
  return Math.max(1, Math.min(MAX_PAGE_LIMIT, Math.trunc(limit)));
}

export function buildExportPath(params: ExportQueryParams): string {
  const query = new URLSearchParams({
    format: params.format,
    limit: String(clampExportLimit(params.limit)),
  });
  if (params.since) query.set("since", params.since);
  if (params.until) query.set("until", params.until);
  if (params.kind === "summary") {
    if (!params.family || !params.grain) {
      throw new Error(
        "Summary exports require a statistics family and UTC grain.",
      );
    }
    query.set("family", params.family);
    query.set("grain", params.grain);
    if (familyUsesScope(params.family)) {
      query.set("scope", params.scope ?? "all");
    }
  }
  if (params.page_cursor) {
    query.set("page_cursor", params.page_cursor);
  }
  return `/api/v1/exports/${encodeURIComponent(params.kind)}?${query}`;
}

function defaultTriggerDownload(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  link.rel = "noopener";
  link.style.display = "none";
  document.body.append(link);
  try {
    link.click();
  } catch (error) {
    URL.revokeObjectURL(objectUrl);
    throw error;
  } finally {
    link.remove();
  }
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 1_000);
}

function parseOptionalHeader(headers: Headers, name: string): string | null {
  const value = headers.get(name)?.trim();
  return value ? value : null;
}

export async function downloadExportPage(
  params: ExportQueryParams,
  signal?: AbortSignal,
  deps: ExportDownloadDependencies = {},
): Promise<ExportPageResult> {
  const relativePath = buildExportPath(params);
  // Enforce same-origin API path only; never contact external hosts.
  if (!relativePath.startsWith("/api/v1/exports/")) {
    throw new Error("Export path must stay on the same-origin BunnyUI API.");
  }
  const fetchFn = deps.fetchImpl ?? fetch;
  const accept =
    params.format === "csv"
      ? "text/csv, application/problem+json"
      : "application/x-ndjson, application/problem+json";

  const response = await fetchFn(relativePath, {
    method: "GET",
    credentials: "include",
    cache: "no-store",
    headers: { Accept: accept },
    signal,
  });

  if (!response.ok) {
    const problem: unknown = await response.json().catch(() => null);
    const fields =
      problem && typeof problem === "object"
        ? (problem as Record<string, unknown>)
        : {};
    const error = new ApiError(
      response.status,
      typeof fields.code === "string" ? fields.code : "export_failed",
      typeof fields.detail === "string"
        ? fields.detail
        : "The file could not be downloaded. Try again.",
      typeof fields.request_id === "string" ? fields.request_id : null,
    );
    const apiRelativePath = relativePath.replace(/^\/api\/v1/, "");
    if (response.status === 401) notifyUnauthorized(error);
    if (isPermissionDenied(error)) {
      notifyPermissionDenied(error, apiRelativePath);
    }
    throw error;
  }

  const blob = await response.blob();
  if (signal?.aborted) {
    throw new DOMException("The download was canceled.", "AbortError");
  }
  const filename = fixedExportFilename(params.kind, params.format);
  const trigger = deps.triggerDownload ?? defaultTriggerDownload;
  trigger(blob, filename);

  return {
    filename,
    kind: params.kind,
    format: params.format,
    bytes: blob.size,
    nextCursor: parseOptionalHeader(response.headers, "X-Next-Cursor"),
    dataCursor: parseOptionalHeader(response.headers, "X-Data-Cursor"),
    changedSinceStart:
      parseOptionalHeader(
        response.headers,
        "X-Changed-Since-Start",
      )?.toLowerCase() === "true",
  };
}
