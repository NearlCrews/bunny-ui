import { describe, expect, it } from "vitest";
import { nameError, pendingOperation, reasonText } from "./owner";

describe("local owner names", () => {
  it("validates the exact bytes without trimming a permitted name", () => {
    for (const value of [" Pine ", "A".repeat(24), "🐇".repeat(6)])
      expect(nameError(value)).toBe("");
    for (const value of [
      "",
      "  ",
      "A".repeat(25),
      "🐇".repeat(7),
      "Field\nCabin",
      "\uD800",
    ])
      expect(nameError(value)).not.toBe("");
  });
  it("separates uncertain final outcomes from a queued write and pending readback", () => {
    expect(pendingOperation("checking")).toBe(true);
    expect(pendingOperation("queued")).toBe(true);
    expect(pendingOperation("unknown")).toBe(false);
    expect(reasonText("owner_readback_mismatch")).toContain(
      "different owner settings",
    );
  });
});
