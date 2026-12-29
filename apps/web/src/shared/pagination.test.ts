import { describe, expect, it } from "vitest";
import { appendUnique } from "./pagination";

describe("access inventory pagination", () => {
  it("appends records without duplicating page boundaries or losing newer metadata", () => {
    const first = [
      { id: "a", value: "first" },
      { id: "b", value: "old" },
    ];
    const next = [
      { id: "b", value: "updated" },
      { id: "c", value: "next" },
    ];
    expect(appendUnique(first, next)).toEqual([
      { id: "a", value: "first" },
      { id: "b", value: "updated" },
      { id: "c", value: "next" },
    ]);
    expect(first[1]?.value).toBe("old");
  });
});
