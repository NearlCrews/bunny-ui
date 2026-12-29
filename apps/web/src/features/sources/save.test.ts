import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import { SaveTracker } from "./save";

const refusals = [
  [400, "host_denied"],
  [401, "authentication_required"],
  [403, "origin_denied"],
  [404, "not_found"],
  [408, "request_timeout"],
  [409, "source_limit"],
  [413, "request_too_large"],
  [422, "invalid_request"],
  [429, "rate_limited"],
] as const;
const refusal = (status: number, code: string) =>
  new ApiError(status, code, "Refused.");
const conflict = refusal(409, "revision_conflict");
const lost = new TypeError("Failed to fetch");

describe("a save whose answer can get lost", () => {
  it("repeats the exact request after a lost answer, whatever the form holds now", () => {
    const tracker = new SaveTracker<{ name: string }>();
    const body = { name: "Attic" };
    const first = tracker.prepare(null, body);
    expect(first.key).toMatch(/^[0-9a-f-]{36}$/);
    expect(tracker.fail(first, lost)).toBe("uncertain");

    body.name = "Changed later";
    const again = tracker.prepare("another", body);
    expect(again).toBe(first);
    expect(again).toMatchObject({ id: null, body: { name: "Attic" } });
    expect(tracker.pending).toBe(first);
  });

  it.each([500, 502, 503, 504])("treats status %i as a lost answer", (code) => {
    const tracker = new SaveTracker();
    const first = tracker.prepare("a", {});
    expect(tracker.fail(first, refusal(code, "service"))).toBe("uncertain");
  });

  it.each(refusals)(
    "lets a person correct a request refused with %i %s",
    (status, code) => {
      const tracker = new SaveTracker<{ name: string }>();
      const first = tracker.prepare(null, { name: "a" });
      expect(tracker.fail(first, refusal(status, code))).toBe("rejected");
      expect(tracker.pending).toBeNull();
      // Nothing was stored, and the refused request can hold a password.
      expect(tracker.prepare(null, { name: "a" }).key).not.toBe(first.key);
    },
  );

  it("stays with the lost request while repeats are refused, until one succeeds", () => {
    const tracker = new SaveTracker<{ name: string }>();
    const first = tracker.prepare(null, { name: "a" });
    tracker.fail(first, lost);
    for (const [status, code] of refusals) {
      expect(tracker.fail(first, refusal(status, code)), code).toBe(
        "uncertain",
      );
      expect(tracker.prepare(null, { name: "b" })).toBe(first);
    }
    tracker.reset();
    expect(tracker.pending).toBeNull();
    expect(tracker.prepare(null, { name: "a" }).key).not.toBe(first.key);
  });

  it("gives up the request when somebody else changed the settings", () => {
    const tracker = new SaveTracker<{ name: string }>();
    const first = tracker.prepare("a", { name: "a" });
    tracker.fail(first, lost);
    expect(tracker.fail(first, conflict)).toBe("conflict");
    expect(tracker.pending).toBeNull();
    expect(tracker.prepare("a", { name: "a" }).key).not.toBe(first.key);
  });
});
