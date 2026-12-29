import { describe, expect, it } from "vitest";
import {
  IMPERIAL,
  METRIC,
  measured,
  measureOf,
  roughDistance,
  unitsOf,
  wholeDistance,
} from "./units";

describe("the units of a region", () => {
  it.each([
    ["en-US", true, true],
    ["en", true, true],
    ["es-US", true, true],
    // Roads in miles, and the weather in degrees Celsius.
    ["en-GB", true, false],
    ["my", true, false],
    ["de-DE", false, false],
    ["fr", false, false],
    ["en-AU", false, false],
    ["", false, false],
    ["not a language", false, false],
  ])("follows the language %j", (language, miles, fahrenheit) => {
    expect(unitsOf("device", language)).toEqual({ miles, fahrenheit });
  });

  it("puts a choice before the region", () => {
    expect(unitsOf("metric", "en-US")).toEqual(METRIC);
    expect(unitsOf("imperial", "de-DE")).toEqual(IMPERIAL);
  });
});

describe("a stored value with its unit", () => {
  it.each([
    [273.15, "K", "0 °C", "32 °F"],
    [255.372, "K", "-17.8 °C", "0 °F"],
    [255.35, "K", "-17.8 °C", "0 °F"],
    [233.15, "K", "-40 °C", "-40 °F"],
    [310.15, "K", "37 °C", "98.6 °F"],
    [101_325, "Pa", "1,013.3 hPa", "29.92 inHg"],
    [0, "mm", "0 mm", "0 in"],
    [25.4, "mm", "25.4 mm", "1 in"],
    [0.02, "mm", "0.02 mm", "0.0008 in"],
    [10, "m/s", "10 m/s", "22.4 mph"],
    [1000, "m", "1,000 m", "3,280.8 ft"],
    [0, "m", "0 m", "0 ft"],
    [1.609_344, "km", "1.61 km", "1 mi"],
  ])("shows %d %s", (value, unit, metric, imperial) => {
    expect(measured(value, unit, METRIC)).toBe(metric);
    expect(measured(value, unit, IMPERIAL)).toBe(imperial);
  });

  it("mixes miles and degrees Celsius where a region does", () => {
    const units = unitsOf("device", "en-GB");
    expect(measured(10, "m/s", units)).toBe("22.4 mph");
    expect(measured(293.15, "K", units)).toBe("20 °C");
    expect(measured(5, "mm", units)).toBe("5 mm");
  });

  it("has no second system for radio values", () => {
    for (const unit of [
      "dB",
      "dBm",
      "MHz",
      "V",
      "A",
      "%",
      "1",
      "s",
      "",
      "constructor",
    ])
      expect(measured(1, unit, IMPERIAL)).toBeNull();
  });

  it("returns to the stored value", () => {
    for (const unit of ["K", "degC", "Pa", "hPa", "mm", "m/s", "m", "km"])
      for (const units of [METRIC, IMPERIAL]) {
        const shown = measureOf(unit, units);
        expect(shown?.toStored(shown.toShown(12.345))).toBeCloseTo(12.345, 9);
      }
  });
});

describe("distances", () => {
  it.each([
    [0.4, "1 m", "1 ft"],
    [999.4, "999 m", "0.6 mi"],
    [999.6, "1.0 km", "0.6 mi"],
    [321, "321 m", "1,100 ft"],
    [322, "322 m", "0.2 mi"],
    [2_915, "2.9 km", "1.8 mi"],
  ])("says %d meters roughly", (meters, metric, imperial) => {
    expect(roughDistance(meters, METRIC)).toBe(metric);
    expect(roughDistance(meters, IMPERIAL)).toBe(imperial);
  });

  it("rounds a fixed distance of a sentence", () => {
    expect([20, 11].map((km) => wholeDistance(km, METRIC))).toEqual([
      "20 km",
      "11 km",
    ]);
    expect([20, 11].map((km) => wholeDistance(km, IMPERIAL))).toEqual([
      "12 miles",
      "7 miles",
    ]);
  });
});
