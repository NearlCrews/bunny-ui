import { expect, it } from "vitest";
import { lineOwner, mqttDash, radioDash } from "./line-look";

/** Round ends add one width to a dash and take it from the gap. */
const seen = (dash: number[], width: number) => ({
  painted: (dash[0] ?? 0) + width,
  clear: (dash[1] ?? 0) - width,
});

it.each([2.5, 3, 3.75, 5, 7.5, 10])(
  "shows the same dashes on the screen at a width of %s",
  (width) => {
    expect(radioDash("own", width)).toEqual([]);
    expect(seen(radioDash("opened", width), width)).toEqual({
      painted: 20,
      clear: 7,
    });
    expect(seen(radioDash("other", width), width)).toEqual({
      painted: 10,
      clear: 6,
    });
  },
);

it("ends a dash at a dot when the line is wider than the dash", () => {
  expect(radioDash("other", 12)).toEqual([0, 18]);
});

it("draws round dots over MQTT that are as far apart as they are wide", () => {
  expect(seen(mqttDash(3.8), 3.8)).toEqual({ painted: 3.8, clear: 3.8 });
});

it.each([
  [["mine", "seal"], "own"],
  [["seal", "mine"], "own"],
  [["hill", "seal"], "opened"],
  [["hill", "lake"], "other"],
  [[null, "lake"], "other"],
] as const)("lets the ends %j decide that a line is %s", (ends, owner) => {
  expect(lineOwner(ends, (id) => id === "mine", "seal")).toBe(owner);
});

it("opens no line while no radio is open", () => {
  expect(lineOwner([null, "lake"], () => false, null)).toBe("other");
});
