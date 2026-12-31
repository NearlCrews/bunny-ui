import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_TRAFFIC_VISIBILITY,
  isLinkTypeVisible,
  readShowAll,
  readTrafficVisibility,
  storeShowAll,
  storeTrafficVisibility,
} from "./traffic-visibility";

describe("traffic visibility preference", () => {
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

  it("defaults to both on and forgets the default in storage", () => {
    expect(readTrafficVisibility()).toEqual(DEFAULT_TRAFFIC_VISIBILITY);
    storeTrafficVisibility({ radio: true, mqtt: false });
    expect(readTrafficVisibility()).toEqual({ radio: true, mqtt: false });
    storeTrafficVisibility({ radio: false, mqtt: true });
    expect(readTrafficVisibility()).toEqual({ radio: false, mqtt: true });
    storeTrafficVisibility({ radio: false, mqtt: false });
    expect(readTrafficVisibility()).toEqual({ radio: false, mqtt: false });
    storeTrafficVisibility({ radio: true, mqtt: true });
    expect(stored.size).toBe(0);
    expect(readTrafficVisibility()).toEqual(DEFAULT_TRAFFIC_VISIBILITY);
  });

  it("ignores unknown stored values and works without storage", () => {
    for (const value of ["", "both", "invalid"]) {
      stored.set("bunnyui.traffic", value);
      expect(readTrafficVisibility()).toEqual(DEFAULT_TRAFFIC_VISIBILITY);
    }
    vi.stubGlobal("localStorage", undefined);
    expect(() =>
      storeTrafficVisibility({ radio: false, mqtt: false }),
    ).not.toThrow();
    expect(readTrafficVisibility()).toEqual(DEFAULT_TRAFFIC_VISIBILITY);
  });

  it("keeps the choice for all known connections apart, and Reset clears it", () => {
    storeTrafficVisibility({ radio: true, mqtt: false });
    expect(readShowAll()).toBeNull();
    storeShowAll(true);
    expect(stored.get("bunnyui.lines")).toBe("all");
    expect(readShowAll()).toBe(true);
    storeShowAll(false);
    expect(stored.get("bunnyui.lines")).toBe("own");
    expect(readShowAll()).toBe(false);
    storeShowAll(null);
    expect(stored.has("bunnyui.lines")).toBe(false);
    expect(readShowAll()).toBeNull();
    expect(readTrafficVisibility()).toEqual({ radio: true, mqtt: false });
  });

  it("lets the size decide after an unknown value and without storage", () => {
    for (const value of ["", "none", "true"]) {
      stored.set("bunnyui.lines", value);
      expect(readShowAll()).toBeNull();
    }
    vi.stubGlobal("localStorage", undefined);
    expect(() => storeShowAll(true)).not.toThrow();
    expect(() => storeShowAll(null)).not.toThrow();
    expect(readShowAll()).toBeNull();
  });

  it("checks radio and MQTT visibility independently", () => {
    expect(isLinkTypeVisible(false, undefined)).toBe(true);
    expect(isLinkTypeVisible(true, undefined)).toBe(true);
    expect(isLinkTypeVisible(false, { radio: true, mqtt: false })).toBe(true);
    expect(isLinkTypeVisible(true, { radio: true, mqtt: false })).toBe(false);
    expect(isLinkTypeVisible(false, { radio: false, mqtt: true })).toBe(false);
    expect(isLinkTypeVisible(true, { radio: false, mqtt: true })).toBe(true);
    expect(isLinkTypeVisible(false, { radio: false, mqtt: false })).toBe(false);
    expect(isLinkTypeVisible(true, { radio: false, mqtt: false })).toBe(false);
  });
});
