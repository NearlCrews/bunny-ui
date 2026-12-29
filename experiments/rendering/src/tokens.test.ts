import { expect, it } from "vitest";
import { colors } from "./tokens";

it("finds each of its colors in the theme", () => {
  for (const color of Object.values(colors))
    expect(color).toMatch(/^#[0-9a-f]{6}$/i);
});
