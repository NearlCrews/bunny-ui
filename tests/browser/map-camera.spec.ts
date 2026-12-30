import { expect, test } from "@playwright/test";
import { createServer, type ViteDevServer } from "vite";
import type {} from "./map-camera-fixture";

let server: ViteDevServer;
test.beforeAll(async () => {
  server = await createServer({
    configFile: false,
    cacheDir: ".cache/bunny-ui/camera-vite",
    optimizeDeps: { entries: ["tests/browser/map-camera-fixture.ts"] },
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
  });
  await server.listen();
});
test.afterAll(async () => server?.close());

test("fractional wheel zoom keeps both line ends on their markers above a phone sheet", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const origin = server.resolvedUrls?.local[0];
  if (!origin) throw new Error("The isolated Vite server has no local URL");
  await page.route("**/*", (route) =>
    route.request().url().startsWith(origin) ? route.continue() : route.abort(),
  );
  await page.route("**/map-camera.html", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html data-theme="light"><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0}#map{position:absolute;inset:0}#sheet{position:absolute;inset:auto 0 0;background:white}</style></head><body><script type="module" src="/tests/browser/map-camera-fixture.ts"></script></body></html>`,
    }),
  );
  await page.goto(new URL("/map-camera.html", origin).href);
  await expect
    .poll(() => page.evaluate(() => Boolean(window.cameraFixture?.sample())))
    .toBe(true);
  await page.evaluate(() => window.cameraFixture.setZoom(10));
  await expect
    .poll(() =>
      page.evaluate(
        () => window.cameraFixture.sample()?.groupEndError ?? Infinity,
      ),
    )
    .toBeLessThan(1.5);
  const sheetSizes = [66, 422, 640, 422];
  const cameraErrors = [];
  for (const height of sheetSizes) {
    await page.evaluate((height) => window.cameraFixture.cover(height), height);
    const error = await page.evaluate(() => window.cameraFixture.cameraError());
    cameraErrors.push(error);
    expect(error).toBeLessThan(1);
  }
  await page.mouse.move(195, 211);
  await page.mouse.wheel(0, -600);
  await expect
    .poll(() =>
      page.evaluate(() => window.cameraFixture.frames.at(-1)?.zoom ?? 0),
    )
    .toBeGreaterThan(10.35);
  const frames = await page.evaluate(() => window.cameraFixture.frames);
  await info.attach("fractional wheel and sheet measurements", {
    body: JSON.stringify({ sheetSizes, cameraErrors, frames }, null, 2),
    contentType: "application/json",
  });
  expect(frames.length).toBeGreaterThan(1);
  for (const frame of frames) {
    expect(frame.selectedEndError).toBeLessThan(1.5);
    expect(frame.groupEndError).toBeLessThan(1.5);
    expect(frame.cameraError).toBeLessThan(1);
  }
});
