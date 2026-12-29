import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "@playwright/test";
import {
  offlineBasemapLaunch,
  withoutBasemap,
} from "./tests/foundation/browser-basemap";

const state = process.env.BUNNY_UI_BROWSER_STATE;
if (!state) throw new Error("Use the owned synthetic MQTT browser runner");
const metadata: {
  fixture_only?: boolean;
  live_mqtt_fixture?: boolean;
  origin?: string;
} = JSON.parse(readFileSync(resolve(state, "browser.json"), "utf8"));
if (
  metadata.fixture_only !== true ||
  metadata.live_mqtt_fixture !== true ||
  !metadata.origin ||
  new URL(metadata.origin).hostname !== "127.0.0.1"
)
  throw new Error("MQTT browser acceptance requires an owned loopback fixture");

export default defineConfig({
  testDir: "./tests/mqtt-browser",
  outputDir: resolve(state, "mqtt-browser-results"),
  forbidOnly: true,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  reporter: "list",
  use: {
    browserName: "chromium",
    baseURL: metadata.origin,
    launchOptions: offlineBasemapLaunch,
    storageState: withoutBasemap(metadata.origin),
    viewport: { width: 1440, height: 1000 },
    reducedMotion: "reduce",
    trace: "off",
    screenshot: "off",
    video: "off",
    serviceWorkers: "block",
  },
});
