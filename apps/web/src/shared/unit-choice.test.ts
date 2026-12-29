import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IMPERIAL, METRIC } from "./units";

const storageKey = "bunnyui.units";

async function setup(language = "en-US") {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  };
  const navigator = { language };
  const window = new EventTarget();
  vi.stubGlobal("localStorage", storage);
  vi.stubGlobal("navigator", navigator);
  vi.stubGlobal("window", window);
  const units = await import("./unit-choice");
  const listener = vi.fn();
  const stop = units.onUnitsChange(listener);
  units.startUnits();
  return {
    units,
    values,
    listener,
    stop,
    languageChanged(next: string) {
      navigator.language = next;
      window.dispatchEvent(new Event("languagechange"));
    },
    storageChanged(key: string | null, storageArea: unknown = storage) {
      window.dispatchEvent(
        Object.assign(new Event("storage"), { key, storageArea }),
      );
    },
  };
}

beforeEach(() => vi.resetModules());
afterEach(() => vi.unstubAllGlobals());

describe("the choice of units", () => {
  it("follows the device until a person chooses, and again after a reset", async () => {
    const { units, values, listener, languageChanged, stop } = await setup();
    expect(units.liveUnitChoice()).toBe("device");
    expect(units.readUnits()).toEqual(IMPERIAL);
    languageChanged("de-DE");
    expect(units.readUnits()).toEqual(METRIC);
    expect(listener).toHaveBeenCalledTimes(1);

    units.chooseUnits("imperial");
    expect(values.get(storageKey)).toBe("imperial");
    expect(units.liveUnits()).toEqual(IMPERIAL);
    expect(listener).toHaveBeenCalledTimes(2);

    units.chooseUnits("device");
    expect(values.has(storageKey)).toBe(false);
    expect(units.readUnits()).toEqual(METRIC);
    stop();
    units.chooseUnits("imperial");
    expect(listener).toHaveBeenCalledTimes(3);
  });

  it("reads a stored choice, and ignores one that it does not know", async () => {
    const { units, values } = await setup();
    values.set(storageKey, "metric");
    expect(units.readUnits()).toEqual(METRIC);
    values.set(storageKey, "cubits");
    expect(units.liveUnitChoice()).toBe("device");
  });

  it("follows the other tabs", async () => {
    const { units, values, listener, storageChanged } = await setup();
    values.set(storageKey, "metric");
    storageChanged("unrelated");
    storageChanged(storageKey, {});
    expect(listener).not.toHaveBeenCalled();
    storageChanged(storageKey);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(units.liveUnitChoice()).toBe("metric");
    values.clear();
    storageChanged(null);
    expect(units.readUnits()).toEqual(IMPERIAL);
  });

  it("keeps a choice for the open tab when the browser refuses storage", async () => {
    const { units } = await setup();
    const denied = () => {
      throw new Error("Storage denied");
    };
    vi.stubGlobal("localStorage", {
      getItem: denied,
      setItem: denied,
      removeItem: denied,
    });
    expect(units.liveUnitChoice()).toBe("device");
    units.chooseUnits("metric");
    expect(units.readUnits()).toEqual(METRIC);
  });
});
