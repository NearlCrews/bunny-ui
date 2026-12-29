import { expect, type Page } from "@playwright/test";
import type { StyleSpecification } from "maplibre-gl";
import { POSITRON_STYLE } from "./browser-basemap";

const tiles = "https://tiles.openfreemap.org/fixture-theme";

// One vector tile around Fixture Ridge, with a water polygon, a road, and a place.
const tile = Buffer.from(
  "GiIKBXdhdGVyEhQYAyIQCfYN6DIakAMAAOADjwMADyiAIHgCGiQKDnRyYW5zcG9ydGF0aW9uEg0YAiIJCYIUoDYKkAMAKIAgeAIaFwoFcGxhY2USCRgBIgUJthWaMyiAIHgC",
  "base64",
);

const layerSource = { source: "fixture" } as const;
const originalColor = "#ff007f";
const background = {
  id: "background",
  type: "background",
  paint: { "background-color": originalColor },
} as const;
const style: StyleSpecification = {
  version: 8,
  sources: {
    fixture: {
      type: "vector",
      tiles: [`${tiles}/{z}/{x}/{y}.pbf`],
      minzoom: 12,
      maxzoom: 12,
    },
  },
  layers: [
    background,
    {
      ...layerSource,
      id: "water",
      "source-layer": "water",
      type: "fill",
      paint: { "fill-color": originalColor },
    },
    {
      ...layerSource,
      id: "road_primary",
      "source-layer": "transportation",
      type: "line",
      paint: { "line-color": originalColor, "line-width": 12 },
    },
    {
      ...layerSource,
      id: "place_city",
      "source-layer": "place",
      type: "symbol",
      layout: {
        "text-field": "PLACE",
        "text-font": ["sans-serif"],
        "text-size": 24,
        "text-allow-overlap": true,
      },
      paint: { "text-color": originalColor },
    },
  ],
};

export async function routePositron(page: Page, vector = false) {
  const requests: string[] = [];
  const headers = { "access-control-allow-origin": "*" };
  await page.route("https://tiles.openfreemap.org/**", async (route) => {
    const address = route.request().url();
    requests.push(address);
    if (address === POSITRON_STYLE) {
      await route.fulfill({
        headers,
        json: vector
          ? style
          : { version: 8, sources: {}, layers: [background] },
      });
    } else if (vector && address.startsWith(`${tiles}/`)) {
      await route.fulfill({
        headers,
        contentType: "application/vnd.mapbox-vector-tile",
        body: address === `${tiles}/12/2174/1471.pbf` ? tile : Buffer.alloc(0),
      });
    } else {
      await route.abort("internetdisconnected");
    }
  });
  return requests;
}

declare global {
  interface Window {
    themeLayoutRequests: number;
  }
}

export async function observeDrawing(page: Page): Promise<void> {
  await page.addInitScript(() => {
    // Keep the real WebGL framebuffer readable after the browser composites it.
    const context = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (
      this: HTMLCanvasElement,
      id: string,
      options?: WebGLContextAttributes,
    ) {
      const attributes = id.startsWith("webgl")
        ? { ...options, preserveDrawingBuffer: true }
        : options;
      return Reflect.apply(context, this, [id, attributes]);
    } as typeof context;

    window.themeLayoutRequests = 0;
    const postMessage = Worker.prototype.postMessage;
    Worker.prototype.postMessage = function (
      this: Worker,
      message: unknown,
      ...rest: unknown[]
    ) {
      if (
        message &&
        typeof message === "object" &&
        "revision" in message &&
        "nodes" in message &&
        "links" in message
      ) {
        window.themeLayoutRequests += 1;
      }
      return Reflect.apply(postMessage, this, [message, ...rest]);
    };
  });
}

type Sample = { count: number; x: number; y: number };

export function sampleCanvas(page: Page, roles: readonly string[]) {
  return page.locator(".renderer-canvas").evaluate((container, roles) => {
    const tokens = getComputedStyle(document.documentElement);
    const scratch = document.createElement("canvas");
    const pixels = scratch.getContext("2d", { willReadFrequently: true });
    if (!pixels) throw new Error("Cannot read canvas pixels");
    const samples: Record<string, Sample> = {};
    const wanted: { color: [number, number, number]; sample: Sample }[] = [];
    for (const role of roles) {
      const value = tokens.getPropertyValue(`--color-${role}`).trim();
      if (!value) throw new Error(`Missing theme role ${role}`);
      pixels.fillStyle = value;
      pixels.fillRect(0, 0, 1, 1);
      const [r = 0, g = 0, b = 0] = pixels.getImageData(0, 0, 1, 1).data;
      const sample = { count: 0, x: 0, y: 0 };
      samples[role] = sample;
      wanted.push({ color: [r, g, b], sample });
    }
    for (const canvas of container.querySelectorAll("canvas")) {
      const { width, height } = canvas;
      if (!width || !height) continue;
      scratch.width = width;
      scratch.height = height;
      pixels.drawImage(canvas, 0, 0);
      const data = pixels.getImageData(0, 0, width, height).data;
      for (let offset = 0; offset < data.length; offset += 4) {
        if ((data[offset + 3] ?? 0) < 250) continue;
        // The graphics driver can round a channel by one step.
        const sample = wanted.find(({ color }) =>
          color.every(
            (value, channel) =>
              Math.abs(value - (data[offset + channel] ?? 0)) <= 1,
          ),
        )?.sample;
        if (!sample) continue;
        sample.count += 1;
        sample.x += (offset / 4) % width;
        sample.y += Math.floor(offset / 4 / width);
      }
    }
    for (const sample of Object.values(samples)) {
      if (!sample.count) continue;
      sample.x /= sample.count;
      sample.y /= sample.count;
    }
    return samples;
  }, roles);
}

export async function canvasColors(page: Page, roles: readonly string[]) {
  let samples: Record<string, Sample> = {};
  await expect
    .poll(
      async () => {
        samples = await sampleCanvas(page, roles);
        return roles.filter((role) => (samples[role]?.count ?? 0) < 4);
      },
      { message: "Theme roles missing from the rendered pixels" },
    )
    .toEqual([]);
  return samples;
}
