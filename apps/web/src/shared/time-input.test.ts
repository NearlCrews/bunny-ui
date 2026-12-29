import { describe, expect, it } from "vitest";
import {
  fromLocalInput,
  parseExpiry,
  parseMoment,
  toLocalInput,
} from "./time-input";

describe("time fields in the zone of the person", () => {
  it("returns the same moment that a field showed", () => {
    expect(toLocalInput("2026-12-22T17:30:45.000Z")).toBe("2026-12-22T12:30");
    expect(fromLocalInput("2026-12-22T12:30")).toBe("2026-12-22T17:30:00.000Z");
    // Daylight saving time moves the clock, not the moment.
    expect(fromLocalInput("2026-07-01T12:30")).toBe("2026-07-01T16:30:00.000Z");
    expect(toLocalInput("not-a-time")).toBe("");
    expect(fromLocalInput(" ")).toBeNull();
  });

  it("accepts only a moment in UTC from an address", () => {
    expect(parseMoment("2026-12-22T12:00Z")?.toISOString()).toBe(
      "2026-12-22T12:00:00.000Z",
    );
    for (const value of [
      "2026-12-22T12:00",
      "2026-12-22T12:00+02:00",
      "2026-02-30T12:00Z",
      "2026-02-29T10:00Z",
      "",
    ])
      expect(parseMoment(value), value).toBeNull();
  });

  it("checks an end date, which is optional", () => {
    const now = new Date("2026-12-23T12:00:00Z");
    expect(parseExpiry("", now)).toEqual({ ok: true, iso: null });
    expect(parseExpiry("2026-12-23T07:30", now)).toEqual({
      ok: true,
      iso: "2026-12-23T12:30:00.000Z",
    });
    expect(parseExpiry("2026-12-23T07:00", now).ok).toBe(false);
    expect(parseExpiry("soon", now).ok).toBe(false);
  });
});
