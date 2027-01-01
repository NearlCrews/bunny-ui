import { describe, expect, it } from "vitest";
import { createMessageChangeTracker } from "./message-change";

describe("createMessageChangeTracker", () => {
  it("ignores the first cursor and unchanged inputs, then fires on cursor or revision change", () => {
    const tracker = createMessageChangeTracker(2);
    expect(tracker.check(null, 2)).toBe(false);
    expect(tracker.check("cursor-1", 2)).toBe(false);
    expect(tracker.check("cursor-1", 2)).toBe(false);
    expect(tracker.check(null, 2)).toBe(false);
    expect(tracker.check("cursor-1", 2)).toBe(false);
    expect(tracker.check("cursor-2", 2)).toBe(true);
    expect(tracker.check("cursor-2", 2)).toBe(false);
    expect(tracker.check("cursor-2", 3)).toBe(true);
    expect(tracker.check("cursor-2", 3)).toBe(false);
  });

  it("forgets the previous cursor on reset", () => {
    const tracker = createMessageChangeTracker(1);
    expect(tracker.check("cursor-1", 1)).toBe(false);
    tracker.reset(1);
    expect(tracker.check("cursor-2", 1)).toBe(false);
    expect(tracker.check("cursor-3", 1)).toBe(true);
  });
});
