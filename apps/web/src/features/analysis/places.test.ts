import { describe, expect, it } from "vitest";
import type { Town } from "../../shared/weather-api";
import {
  distinctLabels,
  freeName,
  radioPlaces,
  rounded,
  townText,
} from "./places";

const at = (latitude: number, longitude: number) => ({ latitude, longitude });
const town = (changes: Partial<Town> = {}): Town => ({
  name: "Berlin",
  region: "New Hampshire",
  country: "United States",
  place: at(44.5, -71.2),
  ...changes,
});

describe("the place of an own radio", () => {
  const node = (
    id: string,
    own_source_id: string | null,
    position: { latitude: number; longitude: number } | null,
  ) => ({ id, name: id, own_source_id, position });
  const sources = [
    { id: "off", state: "disconnected" },
    { id: "on", state: "connected" },
    { id: "replay", state: "simulated" },
  ];

  it("lists only own radios with a known place, the connected ones first", () => {
    const nodes = [
      node("Attic", "off", at(1, 1)),
      node("Shed", "replay", at(2, 2)),
      node("Cabin", "on", at(3, 3)),
      node("Without a place", "on", null),
      node("Somebody else", null, at(4, 4)),
      node("Without a connection", "gone", at(5, 5)),
    ];
    expect(radioPlaces({ nodes, sources }).map((item) => item.id)).toEqual([
      "Cabin",
      "Shed",
      "Attic",
      "Without a connection",
    ]);
    expect(radioPlaces({ nodes: [], sources })).toEqual([]);
  });

  it("keeps the equator, and rounds before the place leaves the page", () => {
    const nodes = [node("Buoy", "on", at(0, -47.9512))];
    expect(radioPlaces({ nodes, sources })[0]?.place).toEqual(at(0, -48));
    expect(rounded(at(10.25, -123.75))).toEqual(at(10.2, -123.8));
    expect(Object.is(rounded(at(-0.01, 5)).latitude, 0)).toBe(true);
  });
});

describe("the names of towns", () => {
  it("joins what is known, without a repeated word", () => {
    expect(townText(town())).toBe("Berlin, New Hampshire, United States");
    expect(townText(town({ region: null }))).toBe("Berlin, United States");
    expect(
      townText(town({ name: "Singapore", region: null, country: "Singapore" })),
    ).toBe("Singapore");
  });

  it("adds the place only to choices with the same words", () => {
    expect(
      distinctLabels([
        { label: "Franklin", place: at(42.9, -88) },
        { label: "Franklin", place: at(44.6, -90) },
        { label: "Berlin", place: at(52.5, 13.4) },
      ]),
    ).toEqual(["Franklin (42.9, -88.0)", "Franklin (44.6, -90.0)", "Berlin"]);
  });
});

describe("a suggested name", () => {
  it("is the first one that no other place has", () => {
    const names = ["Berlin", "Berlin, New Hampshire"];
    expect(freeName(names, [])).toBe("Berlin");
    expect(freeName(names, ["Berlin"])).toBe("Berlin, New Hampshire");
    expect(freeName(names, names)).toBe("Berlin 2");
    expect(freeName(["Attic"], ["Attic", "Attic 2"])).toBe("Attic 3");
  });

  it("has only what the service accepts", () => {
    expect(freeName(["  Bob's\t\u200bCabin \u{1f3d4}\ufe0f "], [])).toBe(
      "Bob's Cabin \u{1f3d4}\ufe0f",
    );
    expect(freeName(["\u200b", ""], [])).toBe("My place");
    expect(freeName(["x".repeat(80)], [])).toBe("x".repeat(60));
    const long = "\u{1f3d4}".repeat(60);
    const numbered = freeName([long], [long]);
    expect(numbered).toBe(`${"\u{1f3d4}".repeat(56)} 2`);
  });
});
