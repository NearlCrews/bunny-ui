import { describe, expect, it } from "vitest";
import { matching, type Option } from "./suggest";

const options: Option[] = [
  ["!00000001", "Fictional Barn"],
  ["!00000002", "Barn Owl"],
  ["!0000beef", "Ridge"],
];

describe("matching", () => {
  it("puts the names that start with the text first", () => {
    expect(matching(options, " barn ").map(([value]) => value)).toEqual([
      "!00000002",
      "!00000001",
    ]);
  });

  it("finds a value, and keeps the order without a text", () => {
    expect(matching(options, "BEEF")).toEqual([options[2]]);
    expect(matching(options, "")).toEqual(options);
    expect(matching(options, "nobody")).toEqual([]);
  });
});
