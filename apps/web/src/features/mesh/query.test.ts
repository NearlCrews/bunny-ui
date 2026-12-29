import { describe, expect, it } from "vitest";
import {
  countActiveFilters,
  emptyFilters,
  hasExplicitRange,
  utcRange,
  workspaceQuery,
} from "./query";

describe("workspace query boundaries", () => {
  it("keeps filter identities distinct and safely encodes names", () => {
    const query = new URLSearchParams(
      workspaceQuery({
        ...emptyFilters(),
        search: " Ridge + west ",
        protocol: "meshtastic",
        source: "source/one",
        watched: "false",
      }),
    );
    expect(query.get("search")).toBe("Ridge + west");
    expect(query.get("source")).toBe("source/one");
    expect(query.get("watched")).toBe("false");
    expect(query.has("network")).toBe(false);
  });

  it("reads the moments of an address, whatever the time zone of the browser is", () => {
    expect(
      utcRange("2026-12-22T12:00:00.000Z", "2026-12-23T12:00:00Z"),
    ).toEqual({
      since: "2026-12-22T12:00:00.000Z",
      until: "2026-12-23T12:00:00.000Z",
    });
  });

  it.each([
    ["", "2026-12-23T12:00Z"],
    ["2026-12-23T12:00Z", "2026-12-23T12:00Z"],
    ["2026-12-24T12:00Z", "2026-12-23T12:00Z"],
    ["2026-10-01T00:00Z", "2026-12-23T12:00Z"],
    ["2026-12-22T12:00", "2026-12-23T12:00Z"],
    ["invalid", "2026-12-23T12:00Z"],
    ["2026-02-30T12:00Z", "2026-03-02T12:00Z"],
    ["2026-12-22T12:00+02:00", "2026-12-23T12:00Z"],
  ])("rejects invalid or unbounded ranges", (since, until) => {
    expect(() => utcRange(since, until)).toThrow(
      "Choose a start before the end",
    );
  });

  it("detects explicit time bounds in a workspace query", () => {
    expect(hasExplicitRange("")).toBe(false);
    expect(hasExplicitRange("search=Ridge&protocol=meshtastic")).toBe(false);
    expect(
      hasExplicitRange(
        "since=2026-12-22T12%3A00%3A00.000Z&until=2026-12-23T12%3A00%3A00.000Z",
      ),
    ).toBe(true);
    expect(hasExplicitRange("until=2026-12-23T12%3A00%3A00.000Z")).toBe(true);
  });

  it("counts active filters", () => {
    expect(countActiveFilters(emptyFilters())).toBe(0);
    expect(
      countActiveFilters({
        ...emptyFilters(),
        protocol: "meshcore",
        source: "fixture-radio",
        since: "2026-12-22T12:00:00.000Z",
        until: "2026-12-23T12:00:00.000Z",
      }),
    ).toBe(3);
  });
});
