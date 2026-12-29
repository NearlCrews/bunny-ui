import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const storageKey = "bunnyui.theme";

async function setup(initialTheme?: string) {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  };
  const root = { dataset: { theme: initialTheme } };
  const setAttribute = vi.fn();
  const document = {
    documentElement: root,
    querySelector: vi.fn(() => ({ setAttribute })),
  };
  const getPropertyValue = vi.fn(() =>
    root.dataset.theme === "light" ? "  #ffffff  " : "  #121719  ",
  );
  const device = Object.assign(new EventTarget(), { matches: true });
  const window = new EventTarget();
  const matchMedia = vi.fn(() => device);
  vi.stubGlobal("localStorage", storage);
  vi.stubGlobal("document", document);
  vi.stubGlobal("getComputedStyle", () => ({ getPropertyValue }));
  vi.stubGlobal("matchMedia", matchMedia);
  vi.stubGlobal("window", window);

  return {
    theme: await import("./theme"),
    root,
    values,
    setAttribute,
    getPropertyValue,
    matchMedia,
    setDeviceLight(matches: boolean) {
      device.matches = matches;
      device.dispatchEvent(new Event("change"));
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

describe("theme choice", () => {
  it("applies the device theme with no preference or initial attribute", async () => {
    const { theme, root, matchMedia, getPropertyValue, setAttribute } =
      await setup();

    expect(theme.readThemeChoice()).toBe("device");
    theme.startTheme();

    expect(matchMedia).toHaveBeenCalledWith("(prefers-color-scheme: light)");
    expect(root.dataset.theme).toBe("light");
    expect(getPropertyValue).toHaveBeenCalledWith("--color-background-canvas");
    expect(setAttribute).toHaveBeenLastCalledWith("content", "#ffffff");
  });

  it("repairs a wrong initial theme and still sets the browser color when it is correct", async () => {
    const { theme, root, values, setAttribute } = await setup("light");
    const listener = vi.fn(() => root.dataset.theme);
    theme.onThemeChange(listener);
    values.set(storageKey, "dark");

    theme.startTheme();
    theme.startTheme();

    expect(theme.readThemeChoice()).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(1);
    expect(listener).toHaveReturnedWith("dark");
    expect(setAttribute).toHaveBeenCalledTimes(2);
    expect(setAttribute).toHaveBeenLastCalledWith("content", "#121719");
  });

  it("follows the device live until a theme is chosen, and resumes when reset", async () => {
    const { theme, root, values, setDeviceLight, setAttribute } =
      await setup("light");
    const listener = vi.fn();
    const stop = theme.onThemeChange(listener);
    theme.startTheme();

    setDeviceLight(false);
    expect(root.dataset.theme).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(1);
    expect(setAttribute).toHaveBeenLastCalledWith("content", "#121719");

    theme.chooseTheme("dark");
    expect(values.get(storageKey)).toBe("dark");
    setDeviceLight(true);
    expect(root.dataset.theme).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(1);

    theme.chooseTheme("device");
    expect(values.has(storageKey)).toBe(false);
    expect(root.dataset.theme).toBe("light");
    expect(listener).toHaveBeenCalledTimes(2);

    stop();
    setDeviceLight(false);
    expect(root.dataset.theme).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("tracks local storage changes and clears from other tabs", async () => {
    const { theme, root, values, setDeviceLight, storageChanged } =
      await setup("light");
    const listener = vi.fn();
    theme.onThemeChange(listener);
    values.set(storageKey, "unknown");
    theme.startTheme();
    expect(theme.readThemeChoice()).toBe("device");

    values.set(storageKey, "dark");
    storageChanged("unrelated");
    storageChanged(storageKey, {});
    expect(root.dataset.theme).toBe("light");
    storageChanged(storageKey);
    storageChanged(storageKey);
    expect(root.dataset.theme).toBe("dark");
    expect(theme.readThemeChoice()).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(1);

    values.clear();
    storageChanged(null);
    expect(root.dataset.theme).toBe("light");
    expect(theme.readThemeChoice()).toBe("device");
    setDeviceLight(false);
    expect(root.dataset.theme).toBe("dark");
    expect(listener).toHaveBeenCalledTimes(3);
  });

  it("defaults to the device without storage and keeps a choice for the open tab", async () => {
    const { theme, root, setDeviceLight } = await setup();
    const denyStorage = () => {
      throw new Error("Storage denied");
    };
    vi.stubGlobal("localStorage", {
      getItem: denyStorage,
      setItem: denyStorage,
      removeItem: denyStorage,
    });

    expect(theme.readThemeChoice()).toBe("device");
    theme.startTheme();
    expect(root.dataset.theme).toBe("light");
    theme.chooseTheme("dark");
    expect(theme.readThemeChoice()).toBe("dark");
    expect(root.dataset.theme).toBe("dark");
    theme.chooseTheme("device");
    setDeviceLight(true);
    expect(root.dataset.theme).toBe("light");
  });
});
