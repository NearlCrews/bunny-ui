import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "@playwright/test";
import {
  offlineBasemapLaunch,
  withoutBasemap,
} from "./tests/foundation/browser-basemap";

const state = process.env.BUNNY_UI_BROWSER_STATE;
if (!state) throw new Error("Use the owned compiled-browser fixture runner");
const metadata: { fixture_only?: boolean; origin?: string } = JSON.parse(
  readFileSync(resolve(state, "browser.json"), "utf8"),
);
if (
  metadata.fixture_only !== true ||
  !metadata.origin ||
  new URL(metadata.origin).hostname !== "127.0.0.1"
)
  throw new Error("Browser acceptance requires a marked loopback-only fixture");

const scale = /@fixture-scale\b/;

export default defineConfig({
  testDir: "./tests/foundation",
  outputDir: resolve(state, "browser-results"),
  forbidOnly: true,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  projects: [
    { name: "bootstrap", testMatch: "**/foundation.spec.ts" },
    {
      name: "workspace",
      testIgnore: "**/foundation.spec.ts",
      grepInvert: scale,
      dependencies: ["bootstrap"],
    },
    // Scale data persists in this fixture and otherwise changes the small-mesh tests.
    { name: "scale", grep: scale, dependencies: ["workspace"] },
  ],
  use: {
    browserName: "chromium",
    baseURL: metadata.origin,
    launchOptions: offlineBasemapLaunch,
    storageState: withoutBasemap(metadata.origin),
    viewport: { width: 1440, height: 1000 },
    reducedMotion: "reduce",
    // Times are shown in the zone of the person. It must not be UTC here.
    timezoneId: "America/New_York",
    trace: "off",
    screenshot: "off",
    video: "off",
    serviceWorkers: "block",
  },
});
