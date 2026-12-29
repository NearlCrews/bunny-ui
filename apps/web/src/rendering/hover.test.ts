import { describe, expect, it, vi } from "vitest";

vi.mock("maplibre-gl", () => ({ Marker: class {} }));

import { groupNames } from "./hover";

describe("the names of a group", () => {
  it("says every name of a small group, and counts the rest of a large one", () => {
    expect(groupNames(["Barn", "Ridge"], 2)).toBe("Barn and Ridge");
    expect(groupNames(["Barn", "Lake", "Ridge"], 3)).toBe(
      "Barn, Lake, and Ridge",
    );
    expect(groupNames(["Barn", "Lake", "Ridge"], 1203)).toBe(
      "Barn, Lake, Ridge, and 1,200 more",
    );
  });
});
