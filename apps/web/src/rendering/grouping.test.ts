import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  distanceInWords,
  GROUP_DEFAULT_PX,
  GROUP_MAX_PX,
  GROUP_MIN_PX,
  groupMeters,
  readGrouping,
  screenPixels,
  storeGrouping,
} from "./grouping";

describe("the distance of a group", () => {
  it("halves with each zoom level and shrinks toward the poles", () => {
    const equator = groupMeters(96, 10, 0);
    expect(equator).toBeCloseTo((96 * 40_075_016.686) / (512 * 1024), 3);
    expect(groupMeters(96, 11, 0)).toBeCloseTo(equator / 2, 6);
    expect(groupMeters(192, 10, 0)).toBeCloseTo(equator * 2, 6);
    expect(groupMeters(96, 10, 60)).toBeCloseTo(equator / 2, 6);
    expect(groupMeters(96, 10, -60)).toBeCloseTo(equator / 2, 6);
  });

  it("stays the same between two whole zoom levels, while its size on the screen grows", () => {
    expect(groupMeters(96, 10.9, 45)).toBe(groupMeters(96, 10, 45));
    expect(screenPixels(96, 10)).toBe(96);
    expect(screenPixels(96, 10.5)).toBeCloseTo(96 * Math.SQRT2, 6);
  });

  it.each([
    [1609.344 * 12.4, true, "about 12 miles"],
    [1609.344 * 2.6, true, "about 2.5 miles"],
    [1609.344, true, "about 1 mile"],
    [1609.344 / 2, true, "about half a mile"],
    [1609.344 * 1234, true, "about 1,200 miles"],
    [40, true, "about 130 feet"],
    [19_600, false, "about 20 kilometers"],
    [1000, false, "about 1 kilometer"],
    [430, false, "about 450 meters"],
  ])("says %d meters in words", (meters, miles, words) => {
    expect(distanceInWords(meters, miles)).toBe(words);
  });

  it("never says a distance that is more than about a tenth off", () => {
    for (let meters = 30; meters < 5_000_000; meters *= 1.013) {
      const said = Number(
        /[\d.,]+/.exec(distanceInWords(meters, false))?.[0].replace(/,/g, ""),
      );
      const unit = distanceInWords(meters, false).includes("kilo") ? 1000 : 1;
      expect(Math.abs((said * unit) / meters - 1)).toBeLessThan(0.125);
    }
  });
});

describe("the stored distance", () => {
  const stored = new Map<string, string>();
  beforeEach(() => {
    stored.clear();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value),
      removeItem: (key: string) => stored.delete(key),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("keeps a choice and forgets the default", () => {
    expect(readGrouping()).toBe(GROUP_DEFAULT_PX);
    storeGrouping(180);
    expect(readGrouping()).toBe(180);
    storeGrouping(GROUP_DEFAULT_PX);
    expect(stored.size).toBe(0);
  });

  it("ignores a value that the slider cannot have", () => {
    for (const value of ["", "wide", String(GROUP_MIN_PX - 1), "Infinity"]) {
      stored.set("bunnyui.grouping", value);
      expect(readGrouping()).toBe(GROUP_DEFAULT_PX);
    }
    stored.set("bunnyui.grouping", String(GROUP_MAX_PX));
    expect(readGrouping()).toBe(GROUP_MAX_PX);
  });

  it("works without storage", () => {
    vi.stubGlobal("localStorage", undefined);
    expect(() => storeGrouping(180)).not.toThrow();
    expect(readGrouping()).toBe(GROUP_DEFAULT_PX);
  });
});
