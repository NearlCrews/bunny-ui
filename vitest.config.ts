import { defineConfig } from "vitest/config";

/** Times are shown in the zone of the person, so the tests need a fixed one that is not UTC. */
export default defineConfig({
  test: { env: { TZ: "America/New_York" } },
});
