import { describe, expect, it } from "vitest";
import { bend, RingLimit, schedule } from "./flight";

const at = (longitude: number) => ({ longitude, latitude: 0 });
const places = new Map([
  ["a", at(1)],
  ["b", at(2)],
  ["c", at(3)],
  ["grouped", at(1)],
]);
const leg = (from: string, to: string, known = true) => ({ from, to, known });

describe("schedule", () => {
  it("gives every known hop the same time, one after another", () => {
    const { legs, rings } = schedule(
      { id: "", origin: "a", steps: [[leg("a", "b")], [leg("b", "c")]] },
      places,
    );
    expect(legs.map(({ start, duration }) => [start, duration])).toEqual([
      [350, 850],
      [1_200, 850],
    ]);
    expect(rings.map((ring) => [ring.at, ring.start])).toEqual([
      ["a", 0],
      ["b", 1_200],
      ["c", 2_050],
    ]);
  });

  it("starts all receptions of one packet together", () => {
    const { legs } = schedule(
      { id: "", origin: "a", steps: [[leg("a", "b"), leg("a", "c", false)]] },
      places,
    );
    expect(legs.map(({ start }) => start)).toEqual([350, 350]);
  });

  it("leaves out a hop without a place, and never bridges it", () => {
    const { legs } = schedule(
      {
        id: "",
        origin: "a",
        steps: [[leg("a", "lost")], [leg("lost", "b")], [leg("b", "c")]],
      },
      places,
    );
    expect(legs).toMatchObject([{ from: "b", to: "c", start: 350 }]);
  });

  it("shows only rings inside a group, and for a packet that nobody reported", () => {
    const inside = schedule(
      { id: "", origin: "a", steps: [[leg("a", "grouped")]] },
      places,
    );
    expect(inside.legs).toEqual([]);
    expect(inside.rings.map((ring) => ring.at)).toEqual(["a", "grouped"]);
    const sent = schedule({ id: "", origin: "a", steps: [] }, places);
    expect(sent).toMatchObject({ legs: [], rings: [{ at: "a" }], end: 1_500 });
  });
});

it("starts at most two rings in any second at one place", () => {
  const limit = new RingLimit();
  const allowed = [0, 200, 400, 1_100, 1_150, 1_250].map((start) =>
    limit.allow(at(1), start),
  );
  expect(allowed).toEqual([true, true, false, true, false, true]);
  expect(limit.allow(at(2), 400)).toBe(true);
});

it("bends the way back to the other side, and ends at the marker", () => {
  const there = bend({ x: 0, y: 0 }, { x: 200, y: 0 });
  const back = bend({ x: 200, y: 0 }, { x: 0, y: 0 });
  expect(there(0.5).y).toBeCloseTo(-back(0.5).y);
  expect(Math.abs(there(0.5).y)).toBeGreaterThan(10);
  expect(there(0).x).toBeGreaterThan(8);
  expect(there(1).x).toBeLessThan(192);
});
