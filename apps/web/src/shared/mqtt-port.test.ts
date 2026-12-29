import { expect, it } from "vitest";
import { isOwnPort } from "./mqtt-port";

it("tells a chosen port from the usual one", () => {
  expect(isOwnPort("8883", true)).toBe(false);
  expect(isOwnPort(" 1883 ", false)).toBe(false);
  expect(isOwnPort("1883", true)).toBe(true);
  expect(isOwnPort("8883", false)).toBe(true);
  expect(isOwnPort("9001", false)).toBe(true);
});
