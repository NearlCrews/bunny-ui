import { describe, expect, it } from "vitest";
import {
  editBody,
  nameError,
  pendingOperation,
  reasonText,
  reported,
  settingOf,
  TIMEOUTS,
  timeoutText,
} from "./owner";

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
    expect(pendingOperation("restarting")).toBe(true);
    expect(pendingOperation("unknown")).toBe(false);
    expect(reasonText("owner_readback_mismatch")).toContain(
      "different settings",
    );
  });
});

describe("display timeouts", () => {
  it("says what zero and the longest values do", () => {
    expect(timeoutText(0)).toBe("Firmware default");
    expect(timeoutText(0, 600)).toBe("Firmware default (10 minutes)");
    expect(timeoutText(15)).toBe("15 seconds");
    expect(timeoutText(2_147_482)).not.toContain("As long as possible");
    for (const seconds of [2_147_483, 0xffffffff])
      expect(timeoutText(seconds)).toBe("As long as possible (about 24 days)");
    expect(new Set(TIMEOUTS.map((item) => timeoutText(item))).size).toBe(
      TIMEOUTS.length,
    );
  });

  it("keeps each setting's requests and receipts apart", () => {
    expect(settingOf("rename")).toBe("name");
    expect(settingOf("display_change")).toBe("display");
    expect(editBody("cabin", "rev", "Pine")).toEqual({
      source_id: "cabin",
      revision: "rev",
      long_name: "Pine",
    });
    expect(editBody("cabin", "rev", 0)).toEqual({
      source_id: "cabin",
      revision: "rev",
      seconds: 0,
    });
    const receipt = {
      id: "receipt",
      target_id: "meadow",
      source_id: "cabin",
      action: "display_read" as const,
      state: "verified" as const,
      code: null,
      snapshot: null,
      created_at: "2026-12-31T00:00:00Z",
      expires_at: "2026-12-31T00:01:00Z",
    };
    expect(reported(receipt)).toBeNull();
    expect(
      reported({
        ...receipt,
        display: { seconds: 0, revision: "rev", read_at: receipt.created_at },
      })?.value,
    ).toBe(0);
  });
});
