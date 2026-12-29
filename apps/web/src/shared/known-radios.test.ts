import { expect, it } from "vitest";
import { radiosById } from "./known-radios";

it("lists a radio once, by its name, although two mesh groups hold it", () => {
  expect(
    radiosById([
      { native_id: "!0a0b0c0d", name: "!0a0b0c0d" },
      { native_id: "!0a0b0c0e", name: "Barn" },
      { native_id: "!0a0b0c0d", name: "Attic" },
      { native_id: "!0a0b0c0d", name: "Attic again" },
      { native_id: null, name: "A MeshCore radio" },
    ]),
  ).toEqual([
    ["!0a0b0c0d", "Attic"],
    ["!0a0b0c0e", "Barn"],
  ]);
});
