import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  api,
  errorMessage,
  isPermissionDenied,
  MutationKey,
  notifyPermissionDenied,
  onPermissionDenied,
  onUnauthorized,
  request,
} from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("supported API boundary", () => {
  it("sends credentials only in same-origin bodies, never URL parameters", async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          username: "fixture-owner",
          permissions: ["admin"],
          session_id: "fixture-session",
        }),
      ),
    );
    vi.stubGlobal("fetch", fetcher);
    await api.login("fixture-owner", "synthetic-password-only");
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/auth/login",
      expect.objectContaining({
        credentials: "same-origin",
        cache: "no-store",
        method: "POST",
        body: JSON.stringify({
          username: "fixture-owner",
          password: "synthetic-password-only",
        }),
      }),
    );
    expect(String(fetcher.mock.calls[0]?.[0])).not.toContain(
      "synthetic-password-only",
    );
  });

  it("does not end a new session for the late answer to an earlier one", async () => {
    let refuse = (): void => {};
    const refusal = new Promise<Response>((resolve) => {
      refuse = () => resolve(new Response("{}", { status: 401 }));
    });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockReturnValueOnce(refusal)
      .mockResolvedValueOnce(new Response("{}"))
      .mockResolvedValueOnce(new Response("{}", { status: 401 }));
    vi.stubGlobal("fetch", fetcher);
    const unauthorized = vi.fn();
    const stop = onUnauthorized(unauthorized);
    try {
      const late = request("/workspace");
      await api.login("fixture-owner", "synthetic-password-only");
      refuse();
      await expect(late).rejects.toMatchObject({ code: "session_changed" });
      expect(unauthorized).not.toHaveBeenCalled();
      await expect(request("/workspace")).rejects.toMatchObject({
        status: 401,
      });
      expect(unauthorized).toHaveBeenCalledOnce();
    } finally {
      stop();
    }
  });

  it("preserves an idempotency header and handles a tokenless replay response", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        new Response(JSON.stringify({ id: "fixture-credential", token: null })),
      );
    vi.stubGlobal("fetch", fetcher);
    const result = await api.createCredential(
      "Fixture reader",
      ["observe:read"],
      null,
      "fixture-request-id",
    );
    const options = fetcher.mock.calls[0]?.[1];
    expect(new Headers(options?.headers).get("Idempotency-Key")).toBe(
      "fixture-request-id",
    );
    expect(new Headers(options?.headers).get("Content-Type")).toBe(
      "application/json",
    );
    expect(result.token).toBeNull();
  });

  it("keeps problem metadata and does not expose arbitrary network exception text", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: "permission_denied",
            detail: "Admin permission is required.",
            request_id: "fixture-request",
          }),
          { status: 403 },
        ),
      ),
    );
    await expect(request("/auth/credentials")).rejects.toMatchObject({
      status: 403,
      code: "permission_denied",
      requestId: "fixture-request",
    });
    expect(
      errorMessage(new Error("do-not-display-private-exception")),
    ).not.toContain("private-exception");
    expect(
      errorMessage(new ApiError(429, "rate_limited", "Try again later.")),
    ).toBe("Try again later.");
  });

  it("reuses a mutation key only for retrying the same pending body", () => {
    const mutation = new MutationKey();
    const body = { name: "Fixture reader", scopes: ["observe:read"] };
    const first = mutation.forBody(body);
    expect(mutation.forBody({ ...body })).toBe(first);
    const edited = mutation.forBody({ ...body, name: "Other reader" });
    expect(edited).not.toBe(first);
    mutation.reset();
    expect(mutation.forBody({ ...body, name: "Other reader" })).not.toBe(
      edited,
    );
  });

  it("keeps the same bounded audit range when following a page cursor", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        new Response(JSON.stringify({ items: [], next_cursor: null })),
      );
    vi.stubGlobal("fetch", fetcher);
    const range = {
      since: "2026-12-22T00:00:00Z",
      until: "2026-12-23T00:00:00Z",
    };
    await api.audit(range, "fixture-cursor");
    const url = new URL(
      String(fetcher.mock.calls[0]?.[0]),
      "https://fixture.example",
    );
    expect(url.searchParams.get("since")).toBe(range.since);
    expect(url.searchParams.get("until")).toBe(range.until);
    expect(url.searchParams.get("after")).toBe("fixture-cursor");
    expect(url.searchParams.get("limit")).toBe("50");
  });

  it("notifies permission-denied listeners only for exact 403 permission_denied outside auth/me", async () => {
    const denied = vi.fn<(error: ApiError, path: string) => void>();
    const unauthorized = vi.fn<(error: ApiError) => void>();
    const stopDenied = onPermissionDenied(denied);
    const stopUnauthorized = onUnauthorized(unauthorized);
    try {
      vi.stubGlobal(
        "fetch",
        vi
          .fn<typeof fetch>()
          .mockResolvedValueOnce(
            new Response(
              JSON.stringify({
                code: "permission_denied",
                detail: "This credential does not allow that action.",
                request_id: "fixture-denied",
              }),
              { status: 403 },
            ),
          )
          .mockResolvedValueOnce(
            new Response(
              JSON.stringify({
                code: "origin_denied",
                detail: "The request origin is not allowed.",
                request_id: "fixture-origin",
              }),
              { status: 403 },
            ),
          )
          .mockResolvedValueOnce(
            new Response(
              JSON.stringify({
                code: "host_denied",
                detail: "The request host is not allowed.",
                request_id: "fixture-host",
              }),
              { status: 403 },
            ),
          )
          .mockResolvedValueOnce(new Response("Forbidden", { status: 403 }))
          .mockResolvedValueOnce(
            new Response(
              JSON.stringify({
                code: "permission_denied",
                detail: "This credential does not allow that action.",
                request_id: "fixture-me-denied",
              }),
              { status: 403 },
            ),
          )
          .mockResolvedValueOnce(
            new Response(
              JSON.stringify({
                code: "authentication_required",
                detail: "Sign in to continue.",
                request_id: "fixture-unauth",
              }),
              { status: 401 },
            ),
          ),
      );

      await expect(request("/meshcore/sources")).rejects.toMatchObject({
        status: 403,
        code: "permission_denied",
      });
      expect(denied).toHaveBeenCalledTimes(1);
      expect(denied.mock.calls[0]?.[1]).toBe("/meshcore/sources");
      expect(isPermissionDenied(denied.mock.calls[0]?.[0])).toBe(true);
      expect(unauthorized).not.toHaveBeenCalled();

      await expect(request("/meshcore/sources")).rejects.toMatchObject({
        status: 403,
        code: "origin_denied",
      });
      await expect(request("/meshcore/sources")).rejects.toMatchObject({
        status: 403,
        code: "host_denied",
      });
      await expect(request("/meshcore/sources")).rejects.toMatchObject({
        status: 403,
        code: "request_failed",
      });
      await expect(api.me()).rejects.toMatchObject({
        status: 403,
        code: "permission_denied",
      });
      expect(denied).toHaveBeenCalledTimes(1);
      expect(unauthorized).not.toHaveBeenCalled();

      await expect(request("/meshcore/sources")).rejects.toMatchObject({
        status: 401,
        code: "authentication_required",
      });
      expect(denied).toHaveBeenCalledTimes(1);
      expect(unauthorized).toHaveBeenCalledTimes(1);
    } finally {
      stopDenied();
      stopUnauthorized();
    }
  });

  it("reports the request method with a permission denial and stays compatible with narrower listeners", async () => {
    const denied =
      vi.fn<(error: ApiError, path: string, method: string) => void>();
    const paths: string[] = [];
    const stops = [
      onPermissionDenied(denied),
      onPermissionDenied((_error, path) => paths.push(path)),
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(() =>
        Promise.resolve(
          new Response(
            JSON.stringify({
              code: "permission_denied",
              detail: "This credential does not allow that action.",
            }),
            { status: 403 },
          ),
        ),
      ),
    );
    try {
      const path = "/direct/sources";
      for (const method of [undefined, "POST", "put"]) {
        const result = request(path, { method });
        await expect(result).rejects.toMatchObject({ status: 403 });
      }
      // A shared path reads and writes, so only the method separates them.
      const methods = denied.mock.calls.map((call) => call[2]);
      expect(methods).toEqual(["GET", "POST", "PUT"]);
      expect(paths).toEqual([path, path, path]);

      // Direct notifications default to a read, the strictest interpretation.
      const error = new ApiError(403, "permission_denied", "Fictional denial.");
      notifyPermissionDenied(error, "/exports/raw");
      expect(denied).toHaveBeenLastCalledWith(error, "/exports/raw", "GET");
    } finally {
      for (const stop of stops) stop();
    }
  });

  it("forwards an AbortSignal on api.me and stops notifying unsubscribed permission listeners", async () => {
    const controller = new AbortController();
    const denied = vi.fn();
    const stop = onPermissionDenied(denied);
    stop();
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            username: "fixture-owner",
            permissions: ["observe:read"],
            session_id: "fixture-session",
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            code: "permission_denied",
            detail: "This credential does not allow that action.",
          }),
          { status: 403 },
        ),
      );
    vi.stubGlobal("fetch", fetcher);

    await api.me(controller.signal);
    expect(fetcher.mock.calls[0]?.[1]?.signal).toBe(controller.signal);

    await expect(request("/mqtt/sources")).rejects.toMatchObject({
      status: 403,
      code: "permission_denied",
    });
    expect(denied).not.toHaveBeenCalled();
  });
});
