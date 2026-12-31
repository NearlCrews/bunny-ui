import { describe, expect, it } from "vitest";
import { inline, pendingOperation, TITLES } from "./owner";

describe("radio settings", () => {
  it("separates uncertain final outcomes from a queued write and pending readback", () => {
    for (const state of ["checking", "queued", "restarting"] as const)
      expect(pendingOperation(state)).toBe(true);
    expect(pendingOperation("unknown")).toBe(false);
  });
  it("puts a title inside a sentence", () => {
    expect(inline(TITLES.display)).toBe("display timeout");
  });
});
