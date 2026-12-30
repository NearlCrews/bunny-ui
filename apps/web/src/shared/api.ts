import type {
  AuditPage,
  Credentials,
  Plugins,
  Sessions,
  SetupStatus,
  WorkReceipt,
} from "../../../../contracts/foundation-client/types.gen";
import type { Identity, IssuedCredential, Snapshot } from "./types";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly requestId: string | null = null,
    /** What the service refused about single fields, by their path. */
    public readonly errors: ReadonlyArray<{
      field: string;
      message: string;
    }> = [],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export type UnauthorizedListener = (error: ApiError) => void;
export type PermissionDeniedListener = (
  error: ApiError,
  path: string,
  method: string,
) => void;

/** Grows with each sign-in, so that a late answer cannot end the new session. */
let signIns = 0;
const unauthorizedListeners = new Set<UnauthorizedListener>();
const permissionDeniedListeners = new Set<PermissionDeniedListener>();

export function onUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

export function notifyUnauthorized(error: ApiError): void {
  for (const listener of [...unauthorizedListeners]) listener(error);
}

export function isUnauthorized(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 401;
}

export function onPermissionDenied(
  listener: PermissionDeniedListener,
): () => void {
  permissionDeniedListeners.add(listener);
  return () => {
    permissionDeniedListeners.delete(listener);
  };
}

export function notifyPermissionDenied(
  error: ApiError,
  path: string,
  method = "GET",
): void {
  for (const listener of [...permissionDeniedListeners])
    listener(error, path, method);
}

export function isPermissionDenied(error: unknown): error is ApiError {
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    error.code === "permission_denied"
  );
}

let written: (ok: boolean) => void = () => undefined;

/** The shell learns whether a change was stored, so it knows what is not saved. */
export function onWritten(listener: typeof written): void {
  written = listener;
}

export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (options.body && !headers.has("Content-Type"))
    headers.set("Content-Type", "application/json");
  const session = signIns;
  const response = await fetch(`/api/v1${path}`, {
    ...options,
    credentials: "same-origin",
    cache: "no-store",
    headers,
  });
  if (response.ok && path === "/auth/login") signIns += 1;
  if (options.method && options.method !== "GET") written(response.ok);
  if (response.status === 401 && session !== signIns)
    throw new ApiError(
      425,
      "session_changed",
      "You signed in again in the meantime. Try again.",
      null,
      [],
    );
  if (!response.ok) {
    const problem: unknown = await response.json().catch(() => null);
    const fields =
      problem && typeof problem === "object"
        ? (problem as Record<string, unknown>)
        : {};
    const error = new ApiError(
      response.status,
      typeof fields.code === "string" ? fields.code : "request_failed",
      typeof fields.detail === "string"
        ? fields.detail
        : "The request could not be completed. Try again.",
      typeof fields.request_id === "string" ? fields.request_id : null,
      Array.isArray(fields.errors) ? fields.errors : [],
    );
    if (
      response.status === 401 &&
      path !== "/auth/login" &&
      path !== "/setup" &&
      path !== "/setup/status"
    )
      notifyUnauthorized(error);
    if (
      isPermissionDenied(error) &&
      path !== "/auth/me" &&
      path !== "/auth/login" &&
      path !== "/setup" &&
      path !== "/setup/status"
    )
      notifyPermissionDenied(error, path, options.method?.toUpperCase());
    throw error;
  }
  return response.status === 204
    ? (undefined as T)
    : ((await response.json()) as T);
}

export function write(
  method: string,
  body?: unknown,
  key?: string,
  signal?: AbortSignal,
): RequestInit {
  return {
    method,
    signal,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(key ? { headers: { "Idempotency-Key": key } } : {}),
  };
}

export function past24Hours(): { since: string; until: string } {
  const until = new Date();
  return {
    since: new Date(until.valueOf() - 86_400_000).toISOString(),
    until: until.toISOString(),
  };
}

function pageQuery(after?: string, limit = "50"): URLSearchParams {
  const query = new URLSearchParams({ limit });
  if (after) query.set("after", after);
  return query;
}

export function readIdentity(signal?: AbortSignal): Promise<Identity> {
  return request<Identity>("/auth/me", { signal });
}

export function readSnapshot(signal?: AbortSignal): Promise<Snapshot> {
  return request<Snapshot>("/snapshot", { signal });
}

export const api = {
  setupStatus: () => request<SetupStatus>("/setup/status"),
  setup: (setup_token: string, username: string, password: string) =>
    request<Identity>(
      "/setup",
      write("POST", { setup_token, username, password }),
    ),
  login: (username: string, password: string) =>
    request<Identity>("/auth/login", write("POST", { username, password })),
  logout: () => request<void>("/auth/logout", write("POST")),
  changePassword: (current_password: string, new_password: string) =>
    request<void>(
      "/auth/password",
      write("POST", { current_password, new_password }),
    ),
  me: readIdentity,
  snapshot: readSnapshot,
  watch: (id: string, watched: boolean, key: string) =>
    request<WorkReceipt>(
      `/nodes/${encodeURIComponent(id)}/watched`,
      write("PUT", { watched }, key),
    ),
  sessions: (after?: string, signal?: AbortSignal) =>
    request<Sessions>(`/auth/sessions?${pageQuery(after, "200")}`, { signal }),
  revokeSession: (id: string) =>
    request<void>(`/auth/sessions/${encodeURIComponent(id)}`, write("DELETE")),
  credentials: (after?: string, signal?: AbortSignal) =>
    request<Credentials>(`/auth/credentials?${pageQuery(after)}`, { signal }),
  createCredential: (
    name: string,
    scopes: string[],
    expires_at: string | null,
    key: string,
  ) =>
    request<IssuedCredential>(
      "/auth/credentials",
      write(
        "POST",
        { name, scopes, ...(expires_at ? { expires_at } : {}) },
        key,
      ),
    ),
  revokeCredential: (id: string) =>
    request<void>(
      `/auth/credentials/${encodeURIComponent(id)}`,
      write("DELETE"),
    ),
  audit: (range = past24Hours(), after?: string, signal?: AbortSignal) => {
    const query = pageQuery(after);
    query.set("since", range.since);
    query.set("until", range.until);
    return request<AuditPage>(`/auth/audit?${query}`, { signal });
  },
  plugins: (signal?: AbortSignal) => request<Plugins>("/plugins", { signal }),
};

export function errorMessage(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : "The service could not be reached. Check the connection and try again.";
}

/** A lost answer or a server fault can hide a request that was accepted. */
export const mayHaveArrived = (failure: unknown): boolean =>
  !(failure instanceof ApiError && failure.status < 500);

/** Someone else changed it since it was read. */
export const isRevisionConflict = (failure: unknown): boolean =>
  failure instanceof ApiError && failure.code === "revision_conflict";

export class MutationKey {
  private signature = "";
  private key = "";
  forBody(body: unknown): string {
    const signature = JSON.stringify(body);
    if (signature !== this.signature || !this.key) {
      this.signature = signature;
      this.key = crypto.randomUUID();
    }
    return this.key;
  }
  reset(): void {
    this.signature = "";
    this.key = "";
  }
}
