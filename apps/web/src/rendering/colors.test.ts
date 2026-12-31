import { afterEach, describe, expect, it, vi } from "vitest";
import { rendererColors } from "./colors";

afterEach(() => vi.unstubAllGlobals());

describe("renderer colors", () => {
  it("reads the current CSS roles on each call", () => {
    let theme = "dark";
    vi.stubGlobal("document", { documentElement: {} });
    vi.stubGlobal("matchMedia", () => ({ matches: false }));
    vi.stubGlobal("getComputedStyle", () => ({
      getPropertyValue: (name: string) => ` ${theme} ${name} `,
    }));
    expect(rendererColors()).toMatchObject({
      land: "dark --color-map-land",
      waterName: "dark --color-map-waterName",
      labelHalo: "dark --color-map-labelHalo",
      stale: "dark --color-marker-stale",
      line: "dark --color-map-line",
      lineOpened: "dark --color-map-lineOpened",
      lineOther: "dark --color-map-lineOther",
      lineTrace: "dark --color-map-lineTrace",
      lineLost: "dark --color-map-lineLost",
    });
    theme = "light";
    expect(rendererColors()).toMatchObject({
      land: "light --color-map-land",
      waterName: "light --color-map-waterName",
      labelHalo: "light --color-map-labelHalo",
      stale: "light --color-marker-stale",
      line: "light --color-map-line",
      lineOpened: "light --color-map-lineOpened",
      lineOther: "light --color-map-lineOther",
      lineTrace: "light --color-map-lineTrace",
      lineLost: "light --color-map-lineLost",
    });
  });

  it("resolves renderer roles from the system palette during forced colors", () => {
    const root = {};
    const remove = vi.fn();
    vi.stubGlobal("document", {
      documentElement: root,
      createElement: () => ({ style: {}, remove }),
      body: { append: vi.fn() },
    });
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    vi.stubGlobal(
      "getComputedStyle",
      (element: { style: { color: string } }) => {
        if (element === root) return { getPropertyValue: () => "theme color" };
        return { color: `system ${element.style.color}` };
      },
    );
    expect(rendererColors()).toMatchObject({
      land: "system Canvas",
      green: "system Canvas",
      water: "system Canvas",
      building: "system Canvas",
      road: "system CanvasText",
      border: "system CanvasText",
      place: "system CanvasText",
      waterName: "system CanvasText",
      labelHalo: "system Canvas",
      stale: "system CanvasText",
      line: "system CanvasText",
      lineOpened: "system CanvasText",
      lineOther: "system CanvasText",
      lineTrace: "system CanvasText",
      lineLost: "system CanvasText",
      selected: "system Highlight",
    });
    expect(remove).toHaveBeenCalledTimes(3);
  });
});
