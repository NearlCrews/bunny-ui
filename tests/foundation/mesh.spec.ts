import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type { Workspace } from "../../contracts/foundation-client/types.gen";
import {
  expectRendererResources,
  recordGraphics,
} from "../browser/renderer-resources";
import { POSITRON_STYLE } from "./browser-basemap";
import {
  expectAccessible,
  expectReflow,
  sidewaysOverflow,
} from "./page-checks";
import {
  backLink,
  fact,
  mapOptions,
  openInspector,
  openMapOptions,
  openPlace,
  openRadioPage,
  openReports,
  openSettings,
  openView,
  radioRow,
  selectionHeading,
  selectionPanel,
  showAllRadios,
} from "./workspace-controls";

const state = process.env.BUNNY_UI_BROWSER_STATE;
if (!state) throw new Error("Use the owned compiled-browser fixture runner");
const metadata: {
  fixture_only: boolean;
  origin: string;
  username: string;
  password_file: string;
  setup_token_file: string;
} = JSON.parse(readFileSync(resolve(state, "browser.json"), "utf8"));
if (!metadata.fixture_only || new URL(metadata.origin).hostname !== "127.0.0.1")
  throw new Error("An isolated loopback fixture is required");
const password = readFileSync(metadata.password_file, "utf8").trim();
const evidence = resolve(".cache/bunny-ui/reviews/m2-ui");
mkdirSync(evidence, { recursive: true, mode: 0o700 });
let authenticatedState: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.beforeAll(async ({ request }) => {
  const status = await request.get(`${metadata.origin}/api/v1/setup/status`);
  const setup = (await status.json()) as { claimed: boolean };
  if (!setup.claimed) {
    const created = await request.post(`${metadata.origin}/api/v1/setup`, {
      headers: { Origin: metadata.origin },
      data: {
        setup_token: readFileSync(metadata.setup_token_file, "utf8").trim(),
        username: metadata.username,
        password,
      },
    });
    expect([200, 201]).toContain(created.status());
  }
  const signedIn = await request.post(`${metadata.origin}/api/v1/auth/login`, {
    headers: { Origin: metadata.origin },
    data: { username: metadata.username, password },
  });
  expect(signedIn.status()).toBe(200);
  authenticatedState = await request.storageState();
});

test.beforeEach(async ({ context }) => {
  await context.addCookies(authenticatedState.cookies);
});

async function login(page: Page): Promise<void> {
  await page.goto("/map");
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
}

async function workspace(page: Page, query = ""): Promise<Workspace> {
  const response = await page.request.get(`/api/v1/workspace${query}`);
  expect(response.status()).toBe(200);
  return response.json() as Promise<Workspace>;
}

async function ready(page: Page, mode: "map" | "topology"): Promise<void> {
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-renderer", mode);
  await expect(surface).toHaveAttribute("data-ready", "true");
  await expect(surface).toHaveAttribute("data-webgl2", "true");
}

async function apply(page: Page): Promise<void> {
  const response = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/workspace",
  );
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  expect((await response).status()).toBe(200);
}

test("unifies real replay queries, directional evidence, filters, and paused presentation", async ({
  page,
}) => {
  const external: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      external.push(url.origin);
      await route.abort();
    } else await route.continue();
  });
  await login(page);
  await ready(page, "map");
  const data = await workspace(page);
  expect(data.fixture).toBe(true);
  expect(data.statistics.receptions).toBeGreaterThan(
    data.statistics.logical_packets,
  );
  const unknown = data.nodes.find((node) => node.position === null);
  expect(unknown).toBeDefined();
  for (const mode of ["Map", "Topology", "Map"] as const) {
    await openView(page, mode);
    await ready(page, mode === "Map" ? "map" : "topology");
    await radioRow(page, /Fixture Ridge/).focus();
    await page.keyboard.press("Enter");
    await expect(selectionHeading(page)).toHaveText("Fixture Ridge");
    if (mode === "Topology")
      await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
        "data-rendered-evidence-patterns",
        "0,1,2",
      );
    await page.screenshot({
      path: resolve(evidence, `${mode.toLowerCase()}-1440.png`),
      fullPage: true,
    });
  }
  await openView(page, "Traffic");
  await expect(
    page.getByRole("heading", { name: "Who sent the most" }),
  ).toBeVisible();
  await openMapOptions(page);
  await expect(page.getByTestId("mesh-stat-packets")).toHaveText(
    data.statistics.logical_packets.toLocaleString("en-US"),
  );
  await expect(page.getByTestId("mesh-stat-receptions")).toHaveText(
    data.statistics.receptions.toLocaleString("en-US"),
  );
  const duplicate = data.traffic.find((packet) => packet.reception_count > 1);
  const sender = data.nodes.find((node) => node.id === duplicate?.sender);
  if (!duplicate || !sender)
    throw new Error("The replay needs a repeated packet from a known sender");
  await page
    .locator(`.mesh-traffic button[data-packet-id="${duplicate.id}"]`)
    .click();
  await expect(
    selectionPanel(page)
      .locator(".fact-rows > div")
      .filter({ has: page.getByText("From", { exact: true }) }),
  ).toContainText(sender.name);
  // The page identifies the exact packet, however its row names the sender.
  const packet = await openInspector(page);
  await expect(fact(packet, "BunnyUI ID")).toHaveText(duplicate.id);
  await expect(fact(packet, "Counted")).toHaveText(
    `${duplicate.reception_count}`,
  );
  await expect(packet.locator("section")).toHaveCount(
    duplicate.receptions.length,
  );
  await expect(fact(packet, "Counted as traffic")).toHaveText(
    duplicate.receptions.map((item) => (item.counts_as_traffic ? "Yes" : "No")),
  );
  await page.screenshot({
    path: resolve(evidence, "traffic-1440.png"),
    fullPage: true,
  });
  const serialSource = data.sources.find(
    ({ connection, protocol }) =>
      connection === "serial" && protocol === "meshtastic",
  );
  expect(serialSource).toBeDefined();
  await backLink(page).click();
  await openMapOptions(page);
  await page
    .getByLabel("Received by", { exact: true })
    .selectOption(serialSource?.id ?? "unreachable");
  // That radio hears no MeshCore packet.
  await page
    .getByLabel("Kind of radio", { exact: true })
    .selectOption("meshcore");
  await apply(page);
  await expect(page.getByTestId("mesh-stat-packets")).toHaveText("0");
  await expect(page.getByTestId("mesh-stat-receptions")).toHaveText("0");
  await page.getByLabel("Received by", { exact: true }).selectOption("");
  await apply(page);
  await openView(page, "Topology");
  await ready(page, "topology");
  await openMapOptions(page);
  await expect(page.getByLabel("Kind of radio", { exact: true })).toHaveValue(
    "meshcore",
  );
  await radioRow(page, /Fixture Repeater/).click();
  await expect(await openRadioPage(page, "Place on the map")).toContainText(
    "BunnyUI does not know where this radio is.",
  );
  await backLink(page).click();
  await expect(await openRadioPage(page, "Details")).toContainText(
    "BunnyUI does not know which radios hear this one in this period.",
  );
  await backLink(page).click();
  await expect(selectionHeading(page)).toHaveText("Fixture Repeater");
  await backLink(page).click();
  await openMapOptions(page);
  const cleared = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/workspace",
  );
  await mapOptions(page)
    .getByRole("button", { name: "Clear filters", exact: true })
    .click();
  expect((await cleared).status()).toBe(200);
  await openView(page, "Map");
  await ready(page, "map");
  await page
    .getByRole("button", { name: "Pause live updates", exact: true })
    .click();
  const shell = page.getByTestId("mesh-workspace");
  await expect(shell).toHaveAttribute("data-paused", "true");
  const frozenCursor = await shell.getAttribute("data-cursor");
  const snapshotResponse = await page.request.get("/api/v1/snapshot");
  const snapshot = (await snapshotResponse.json()) as {
    nodes: Array<{ id: string; watched: boolean }>;
  };
  const ridge = snapshot.nodes.find((node) => node.id === "fixture-ridge");
  expect(ridge).toBeDefined();
  const change = await page.request.put("/api/v1/nodes/fixture-ridge/watched", {
    headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
    data: { watched: !ridge?.watched },
  });
  expect(change.status()).toBe(202);
  await expect
    .poll(async () => {
      const current = await page.request.get("/api/v1/snapshot");
      return ((await current.json()) as { cursor: string }).cursor;
    })
    .not.toBe(frozenCursor);
  await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
    "data-snapshot-cursor",
    frozenCursor ?? "",
  );
  await expect(shell).toHaveAttribute("data-cursor", frozenCursor ?? "");
  await page
    .getByRole("button", { name: "Resume live updates", exact: true })
    .click();
  await expect(shell).not.toHaveAttribute("data-cursor", frozenCursor ?? "");
  expect(external).toEqual([]);
  expect(errors).toEqual([]);
});

test("renders compact and enlarged layouts with accessible structured alternatives", async ({
  page,
}) => {
  await login(page);
  await ready(page, "map");
  const ridge = radioRow(page, /Fixture Ridge/);
  const selection = selectionPanel(page);
  const applyFilters = page.getByRole("button", {
    name: "Apply filters",
    exact: true,
  });
  await ridge.click();
  for (const width of [320, 390, 768, 1024, 1440, 1920]) {
    const audited = width === 320 || width === 1440;
    await page.setViewportSize({ width, height: 1000 });
    await expect(selection).toContainText("Fixture Ridge");
    await expectReflow(page);
    if (audited) {
      await expectAccessible(page);
      await page.screenshot({
        path: resolve(evidence, `workspace-${width}.png`),
        fullPage: true,
      });
    }
    await backLink(page).click();
    await expect(selection).toHaveCount(0);
    await expect(ridge).toBeFocused();
    await openMapOptions(page);
    await expect(applyFilters).toBeVisible();
    await expectReflow(page);
    if (audited) await expectAccessible(page);
    await ridge.click();
  }
  for (const width of [320, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const view of ["Topology", "Traffic", "Links", "Map"] as const) {
      await openView(page, view);
      if (view === "Topology" || view === "Map")
        await ready(page, view === "Map" ? "map" : "topology");
      await expectAccessible(page);
    }
    await ridge.click();
    await expect(selection).toContainText("Fixture Ridge");
  }
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  await expectReflow(page);
  await page.setViewportSize({ width: 320, height: 256 });
  await expectReflow(page);
  // The panel scrolls, so the document stays narrow however wide its content is.
  await page.locator(".app-panel-content").evaluate((content) => {
    const wide = document.createElement("div");
    wide.id = "too-wide";
    wide.style.cssText = "inline-size: 500px; block-size: 1px";
    content.append(wide);
  });
  expect(
    (await sidewaysOverflow(page)).flatMap((item) => item.outside),
  ).toContain("div#too-wide.");
  await page.evaluate(() => document.getElementById("too-wide")?.remove());
  await expectReflow(page);
  await page.keyboard.press("Escape");
  await expect(selection).toHaveCount(0);
  // A short window shows the places and the map until the person opens the sheet.
  await expect(page.locator("#main")).toBeFocused();
  await expect(ridge).toBeHidden();
  await page
    .getByRole("button", { name: "Show more of this panel", exact: true })
    .click();
  await openMapOptions(page);
  await expect(applyFilters).toBeVisible();
  await expectReflow(page);
  await radioRow(page, /Fixture Repeater/).click();
  await expect(selection).toContainText("Fixture Repeater");
  expect(
    await page.evaluate(
      () =>
        document
          .getAnimations()
          .filter((animation) => animation.playState === "running").length,
    ),
  ).toBe(0);
});

test("keeps the structured mesh usable after WebGL failure", async ({
  page,
}) => {
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.getContext = () => null;
  });
  await login(page);
  for (const mode of ["Map", "Topology"] as const) {
    await openView(page, mode);
    await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
      "data-phase",
      "failed",
    );
    await expectAccessible(page);
    await radioRow(page, /Fixture Ridge/).click();
    await expect(selectionPanel(page)).toContainText("Fixture Ridge");
    await openView(page, "Links");
    await expect(
      page.getByRole("table", { name: "Links between two radios" }),
    ).toContainText("Fixture Ridge");
    await expect(await openReports(page)).toContainText(
      "Fixture Ridge → to Fixture Base",
    );
  }
});

test("draws the production scale scene and releases it across view changes", async ({
  page,
}) => {
  test.setTimeout(90_000);
  await recordGraphics(page);
  await page.goto("/catalog");
  const measurements: Array<{ mode: string; milliseconds: number }> = [];
  const initial = performance.now();
  await page
    .getByRole("button", { name: "Load 5,000-node rendering example" })
    .click();
  await ready(page, "map");
  measurements.push({
    mode: "map",
    milliseconds: Math.round(performance.now() - initial),
  });
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-node-count", "5000");
  await expect(surface).toHaveAttribute("data-link-count", "10000");
  const first = page.locator(".catalog-render-alternative button").first();
  const selectedName = (await first.innerText()).replace(/^Select /, "");
  await first.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("catalog-selection")).toHaveText(selectedName);
  const catalogRows = page.locator(".catalog-render-alternative button");
  for (const row of [catalogRows.nth(1), catalogRows.first()]) {
    const before = Number(await surface.getAttribute("data-rendered-revision"));
    await row.click();
    await expect
      .poll(async () =>
        Number(await surface.getAttribute("data-rendered-revision")),
      )
      .toBeGreaterThan(before);
    await expect(surface).toHaveAttribute("data-ready", "true");
  }
  // A fast slider keeps the page usable, and the groups follow to the end.
  await page.locator(".renderer-group > summary").click();
  const slider = page.getByRole("slider", { name: "Group radios within" });
  const grouped = page.locator(".renderer-group .renderer-popover p");
  const before = await grouped.innerText();
  const moved = await slider.evaluate(async (input: HTMLInputElement) => {
    const start = performance.now();
    let last = start;
    let longestFrame = 0;
    for (let pixels = 100; pixels <= 240; pixels += 4) {
      input.valueAsNumber = pixels;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await new Promise((done) => requestAnimationFrame(done));
      const now = performance.now();
      longestFrame = Math.max(longestFrame, now - last);
      last = now;
    }
    return { milliseconds: Math.round(last - start), longestFrame };
  });
  await expect(slider).toHaveValue("240");
  await expect(grouped).not.toHaveText(before);
  measurements.push({
    mode: "group-slider",
    milliseconds: moved.milliseconds,
  });
  measurements.push({
    mode: "group-slider-longest-frame",
    milliseconds: Math.round(moved.longestFrame),
  });
  expect(moved.longestFrame).toBeLessThan(1_000);
  await page.getByRole("button", { name: "Reset", exact: true }).click();
  await expect(grouped).toHaveText(before);
  await page.getByRole("button", { name: "Done", exact: true }).click();

  const zoomIn = page.getByRole("button", { name: "Zoom in map", exact: true });
  for (let step = 0; step < 3; step += 1) await zoomIn.click();
  const canvas = page.locator(".renderer-canvas");
  await canvas.scrollIntoViewIfNeeded();
  const dimensions = await canvas.boundingBox();
  if (!dimensions) throw new Error("The rendered map has no dimensions");
  await canvas.click({
    position: { x: dimensions.width / 2, y: dimensions.height / 2 },
  });
  const chooser = page.getByRole("dialog", {
    name: "Which radio?",
  });
  await expect(chooser).toBeVisible();
  await expectAccessible(page, "dialog[open]");
  await chooser.getByLabel("Find a radio").fill("Synthetic Field 51");
  await chooser.getByRole("button", { name: /Synthetic Field 51/ }).click();
  await expect(chooser).not.toBeVisible();
  await expect(page.getByTestId("catalog-selection")).toHaveText(
    "Synthetic Field 51",
  );
  await first.click();
  await expect(page.getByTestId("catalog-selection")).toHaveText(selectedName);
  await expectRendererResources(page, "map");
  for (const [mode, shown] of [
    ["Topology", "topology"],
    ["Map", "map"],
    ["Topology", "topology"],
    ["Map", "map"],
  ] as const) {
    const start = performance.now();
    await page.getByRole("radio", { name: mode, exact: true }).check();
    await ready(page, shown);
    measurements.push({
      mode: shown,
      milliseconds: Math.round(performance.now() - start),
    });
    await expectRendererResources(page, shown);
    await expect(page.getByTestId("catalog-selection")).toHaveText(
      selectedName,
    );
    await expect(page.locator(".renderer-canvas")).toHaveCount(1);
  }
  const revision = Number(await surface.getAttribute("data-rendered-revision"));
  await page.getByLabel("Show all catalog links").check();
  await expect
    .poll(async () =>
      Number(await surface.getAttribute("data-rendered-revision")),
    )
    .toBeGreaterThan(revision);
  await expect(surface).toHaveAttribute("data-ready", "true");
  await page.screenshot({
    path: resolve(evidence, "scale-map.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "Unload rendering example" }).click();
  await expect(surface).toHaveCount(0);
  await expect(page.locator("canvas")).toHaveCount(0);
  await expectRendererResources(page, null);
  writeFileSync(
    resolve(evidence, "render-measurements.json"),
    JSON.stringify(measurements, null, 2),
  );
  expect(
    Math.max(...measurements.map((item) => item.milliseconds)),
  ).toBeLessThan(15_000);
});

test("keeps the newest query, retries failures, and falls back from an unavailable basemap", async ({
  page,
}) => {
  await login(page);
  await ready(page, "map");
  let releaseOld: () => void = () => {};
  const release = new Promise<void>((resolveOld) => {
    releaseOld = resolveOld;
  });
  let oldSeen = false;
  let oldFinished = false;
  await page.route("**/api/v1/workspace?**", async (route) => {
    if (new URL(route.request().url()).searchParams.get("search") !== "Ridge") {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    oldSeen = true;
    await release;
    try {
      await route.fulfill({ response });
    } catch {
      /* The obsolete browser request can already be aborted. */
    } finally {
      oldFinished = true;
    }
  });
  await openMapOptions(page);
  await page.getByLabel("Radio", { exact: true }).fill("Ridge");
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect.poll(() => oldSeen).toBe(true);
  await openMapOptions(page);
  await page.getByLabel("Radio", { exact: true }).fill("Base");
  await apply(page);
  const matches = page.getByRole("heading", {
    name: "1 radio found",
    exact: true,
  });
  await expect(matches).toBeVisible();
  releaseOld();
  await expect.poll(() => oldFinished).toBe(true);
  await expect(matches).toBeVisible();
  await expect(page.locator(".radio-rows")).toContainText("Fixture Base");
  // The other end of a link is on the map, but no filter found it.
  await expect(radioRow(page, /Fixture Ridge/)).toHaveCount(0);
  const previous = await page
    .getByTestId("mesh-workspace")
    .getAttribute("data-cursor");
  await page.route(
    "**/api/v1/workspace?**",
    async (route) => {
      await route.abort("connectionfailed");
    },
    { times: 1 },
  );
  await openMapOptions(page);
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect(
    page.getByText("BunnyUI could not refresh", { exact: true }),
  ).toBeVisible();
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    previous ?? "",
  );
  await expect(page.locator(".radio-rows")).toContainText("Fixture Base");
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(
    page.getByText("BunnyUI could not refresh", { exact: true }),
  ).toHaveCount(0);
  let deniedTileRequests = 0;
  await page.route("https://tiles.openfreemap.org/**", async (route) => {
    deniedTileRequests += 1;
    await route.abort("internetdisconnected");
  });
  await openSettings(page, "Appearance");
  await page.getByRole("radio", { name: "Streets and place names" }).check();
  await ready(page, "map");
  await expect(page.getByTestId("renderer-surface")).toContainText(
    "The map background could not load.",
  );
  expect(deniedTileRequests).toBeGreaterThan(0);
  await openPlace(page, "Map");
  await expect(page.locator(".radio-rows")).toContainText("Fixture Base");
  await page.unroute("https://tiles.openfreemap.org/**");
  const png = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 2;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Cannot create a synthetic tile");
    context.fillStyle = "#121719";
    context.fillRect(0, 0, 2, 2);
    return canvas.toDataURL("image/png").split(",")[1] ?? "";
  });
  let servedTiles = 0;
  let failedLateTiles = 0;
  let failTiles = false;
  await page.route(POSITRON_STYLE, async (route) => {
    await route.fulfill({
      json: {
        version: 8,
        sources: {
          synthetic: {
            type: "raster",
            tiles: ["https://tiles.openfreemap.org/fixture/{z}/{x}/{y}.png"],
            tileSize: 256,
            attribution: "Synthetic test tiles",
          },
        },
        layers: [
          {
            id: "test-background",
            type: "background",
            paint: { "background-color": "#121719" },
          },
          { id: "test-raster", type: "raster", source: "synthetic" },
        ],
      },
    });
  });
  await page.route(
    "https://tiles.openfreemap.org/fixture/**",
    async (route) => {
      if (failTiles) {
        failedLateTiles += 1;
        await route.abort("internetdisconnected");
      } else {
        servedTiles += 1;
        await route.fulfill({
          contentType: "image/png",
          body: Buffer.from(png, "base64"),
        });
      }
    },
  );
  const surface = page.getByTestId("renderer-surface");
  const nodesBefore = await surface.getAttribute("data-node-count");
  const visibleBefore = await surface.getAttribute("data-visible-node-count");
  expect(Number(visibleBefore)).toBeGreaterThan(0);
  await page
    .getByRole("button", { name: "Load it again", exact: true })
    .click();
  await expect.poll(() => servedTiles).toBeGreaterThan(0);
  await ready(page, "map");
  await expect(surface).toContainText("The map background is shown.");
  await expect(page.locator(".maplibregl-ctrl-attrib")).toContainText(
    "Synthetic test tiles",
  );
  failTiles = true;
  await page.getByRole("button", { name: "Zoom in map", exact: true }).click();
  await expect.poll(() => failedLateTiles).toBeGreaterThan(0);
  await expect(surface).toContainText("The map background could not load.");
  await ready(page, "map");
  await expect(surface).toHaveAttribute("data-node-count", nodesBefore ?? "");
  await expect(surface).toHaveAttribute(
    "data-visible-node-count",
    visibleBefore ?? "",
  );
  const failedBeforeRetry = failedLateTiles;
  await page
    .getByRole("button", { name: "Load it again", exact: true })
    .click();
  await expect.poll(() => failedLateTiles).toBeGreaterThan(failedBeforeRetry);
  await expect(surface).toContainText("The map background could not load.");
  await ready(page, "map");
  await expect(surface).toHaveAttribute(
    "data-visible-node-count",
    visibleBefore ?? "",
  );
});

test("projects the database scale fixture through the supported API into both renderers @fixture-scale", async ({
  page,
}) => {
  test.setTimeout(90_000);
  await login(page);
  // Earlier workspace tests can add observations. The scale batch has its own network.
  const before = await workspace(page);
  expect(before.bounds.nodes_truncated).toBe(false);
  const own = before.nodes.filter(
    (node) => node.own_source_id && !node.context_only,
  ).length;
  const nodes = before.statistics.nodes + 5000;
  const packets = before.statistics.logical_packets + 6000;
  const receptions = before.statistics.receptions + 12000;
  const started = performance.now();
  execFileSync(
    process.env.BUNNY_UI_BROWSER_PYTHON ?? "python",
    ["scripts/test_foundation_browser.py", "--state", state, "--install-scale"],
    {
      cwd: resolve(import.meta.dirname, "../.."),
      stdio: "pipe",
      timeout: 20_000,
    },
  );
  await expect(
    page.getByRole("heading", {
      name: `${(nodes - own).toLocaleString("en-US")} radios`,
      exact: true,
    }),
  ).toBeVisible({ timeout: 30_000 });
  await ready(page, "map");
  const response = await workspace(page);
  expect(response.statistics.nodes).toBe(nodes);
  expect(response.nodes).toHaveLength(5000);
  expect(response.bounds.nodes_truncated).toBe(true);
  expect(response.bounds.links_truncated).toBe(true);
  expect(response.statistics.logical_packets).toBe(packets);
  expect(response.statistics.receptions).toBe(receptions);
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-node-count", "5000");
  const mapMilliseconds = Math.round(performance.now() - started);
  const topologyStarted = performance.now();
  await openView(page, "Topology");
  await ready(page, "topology");
  await openMapOptions(page);
  await page.getByLabel("Show every line", { exact: true }).check();
  await ready(page, "topology");
  await expect(surface).toHaveAttribute("data-visible-link-count", "5000");
  await expect(page.getByTestId("renderer-status")).toContainText(
    "at most 5,000 at a time",
  );
  const topologyMilliseconds = Math.round(performance.now() - topologyStarted);
  await page.screenshot({
    path: resolve(evidence, "external-scale-topology-1440.png"),
  });
  await openView(page, "Traffic");
  await openMapOptions(page);
  await expect(page.getByTestId("mesh-stat-packets")).toHaveText(
    packets.toLocaleString("en-US"),
  );
  await expect(page.getByTestId("mesh-stat-receptions")).toHaveText(
    receptions.toLocaleString("en-US"),
  );
  await openView(page, "Map");
  await ready(page, "map");
  const viewportMeasurements = [];
  for (const size of [
    { width: 1920, height: 1080 },
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
    { width: 320, height: 800 },
  ]) {
    await page.setViewportSize(size);
    await ready(page, "map");
    await expectReflow(page);
    await showAllRadios(page);
    await ready(page, "map");
    // The map fills the window, and the panel covers a part of it.
    const map = await page.locator(".renderer-canvas").boundingBox();
    const clear = await page.locator(".renderer-clear").boundingBox();
    if (!map || !clear) throw new Error("The scale map must be visible");
    expect(map).toEqual({ x: 0, y: 0, ...size });
    viewportMeasurements.push({
      ...size,
      clearShare: (clear.width * clear.height) / (size.width * size.height),
    });
    await page.screenshot({
      path: resolve(evidence, `external-scale-map-${size.width}.png`),
    });
  }
  writeFileSync(
    resolve(evidence, "external-scale-viewports.json"),
    JSON.stringify(viewportMeasurements, null, 2),
  );
  for (const viewport of viewportMeasurements)
    expect(viewport.clearShare).toBeGreaterThan(0.25);
  writeFileSync(
    resolve(evidence, "api-render-measurements.json"),
    JSON.stringify(
      {
        mapMilliseconds,
        topologyMilliseconds,
        nodes: response.statistics.nodes,
        returnedNodes: response.nodes.length,
        linkSamples: response.statistics.link_samples,
        packets: response.statistics.logical_packets,
        receptions: response.statistics.receptions,
        cursor: response.cursor,
      },
      null,
      2,
    ),
  );
  expect(mapMilliseconds).toBeLessThan(30_000);
  expect(topologyMilliseconds).toBeLessThan(15_000);
});
