import { afterEach, describe, expect, it, vi } from "vitest";
import { BASEMAP_STYLE, readBasemap, storeBasemap } from "./basemap";

const storageKey = "bunnyui.basemap";

afterEach(() => vi.unstubAllGlobals());

describe("basemap choice", () => {
  it("uses the default map unless storage explicitly contains none", () => {
    const getItem = vi.fn<(key: string) => string | null>();
    vi.stubGlobal("localStorage", { getItem });

    getItem
      .mockReturnValueOnce(null)
      .mockReturnValueOnce("unknown")
      .mockReturnValueOnce("none");
    expect(readBasemap()).toBe(BASEMAP_STYLE);
    expect(readBasemap()).toBe(BASEMAP_STYLE);
    expect(readBasemap()).toBe("");
    expect(getItem).toHaveBeenCalledWith(storageKey);
  });

  it("stores no basemap and removes the preference for the default map", () => {
    const setItem = vi.fn();
    const removeItem = vi.fn();
    vi.stubGlobal("localStorage", { setItem, removeItem });

    storeBasemap("");
    expect(setItem).toHaveBeenCalledWith(storageKey, "none");
    storeBasemap(BASEMAP_STYLE);
    expect(removeItem).toHaveBeenCalledWith(storageKey);
  });

  it("survives a browser that refuses storage", () => {
    const denyStorage = () => {
      throw new Error("Storage denied");
    };
    vi.stubGlobal("localStorage", {
      getItem: denyStorage,
      setItem: denyStorage,
      removeItem: denyStorage,
    });

    expect(readBasemap()).toBe(BASEMAP_STYLE);
    expect(() => storeBasemap("")).not.toThrow();
    expect(() => storeBasemap(BASEMAP_STYLE)).not.toThrow();
  });
});
