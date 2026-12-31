import { expect, test } from "@playwright/test";
import type { ViteDevServer } from "vite";
import { openFixture, serveFixture } from "./fixture-page";
import type {} from "./map-camera-fixture";

let server: ViteDevServer;
test.beforeAll(async () => {
  server = await serveFixture("map-camera");
});
test.afterAll(async () => server?.close());

test("fractional wheel zoom keeps both line ends on their markers above a phone sheet", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openFixture(page, server, "map-camera");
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
