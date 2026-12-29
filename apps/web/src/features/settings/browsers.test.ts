import { describe, expect, it } from "vitest";
import type { Session } from "../../shared/types";
import { activeBrowsers, browsersLine } from "./browsers";

const NOW = Date.parse("2026-12-24T12:00:00Z");
const session = (id: string, changes: Partial<Session> = {}): Session => ({
  id,
  created_at: "2026-12-20T10:00:00Z",
  last_seen_at: "2026-12-24T11:55:00Z",
  expires_at: "2027-03-20T10:00:00Z",
  revoked_at: null,
  current: false,
  ...changes,
});

describe("signed-in browsers", () => {
  it("leaves out the ones that ended, and puts this one first", () => {
    const found = activeBrowsers(
      [
        session("other"),
        session("revoked", { revoked_at: "2026-12-21T10:00:00Z" }),
        session("expired", { expires_at: "2026-12-24T12:00:00Z" }),
        session("unused", { last_seen_at: "2026-11-20T10:00:00Z" }),
        session("this", { current: true }),
      ],
      NOW,
    );
    expect(found.map((item) => item.id)).toEqual(["this", "other"]);
  });

  it("names this browser only when it is in the list", () => {
    expect(browsersLine(1, true)).toBe("Only this one");
    expect(browsersLine(3, true)).toBe("3, including this one");
    expect(browsersLine(3, false)).toBe("3");
  });
});
