import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type { Workspace } from "../../contracts/foundation-client/types.gen";
import { leaving } from "./radio-mesh";
import {
  backLink,
  openInspector,
  openMapOptions,
  openRadioPage,
  openView,
  refreshObservations,
  selectionHeading,
  selectionPanel,
  stopLiveUpdates,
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
if (
  metadata.fixture_only !== true ||
  new URL(metadata.origin).hostname !== "127.0.0.1"
)
  throw new Error("An isolated loopback fixture is required");
const password = readFileSync(metadata.password_file, "utf8").trim();
let authenticatedState: Awaited<ReturnType<APIRequestContext["storageState"]>>;

const radioModule = /\/assets\/RadioDetails-[^/]+\.js$/;
const linkModule = /\/assets\/LinkDetails-[^/]+\.js$/;
const packetModule = /\/assets\/PacketPage-[^/]+\.js$/;
const detailAssets =
  /\/assets\/(PlacePage|RequestsPage|KeyPage|OtherIds|RadioDetails|LinkDetails|PacketPage)-[^/]+\.(js|css)$/;
const nodeData = /^\/api\/v1\/nodes\/[^/]+\/data$/;

test.beforeAll(async ({ request }) => {
  const status = await request.get("/api/v1/setup/status");
  if (!((await status.json()) as { claimed: boolean }).claimed) {
    const setup = await request.post("/api/v1/setup", {
      headers: { Origin: metadata.origin },
      data: {
        setup_token: readFileSync(metadata.setup_token_file, "utf8").trim(),
        username: metadata.username,
        password,
      },
    });
    expect(setup.status()).toBe(200);
  }
  const login = await request.post("/api/v1/auth/login", {
    headers: { Origin: metadata.origin },
    data: { username: metadata.username, password },
  });
  expect(login.status()).toBe(200);
  authenticatedState = await request.storageState();
});

test.beforeEach(async ({ context, page }) => {
  await context.addCookies(authenticatedState.cookies);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:")
      await route.abort();
    else await route.continue();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

/** Collect the path of every request from this page that matches a pattern. */
function recordRequests(page: Page, pattern: RegExp): string[] {
  const paths: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pattern.test(pathname)) paths.push(pathname);
  });
  return paths;
}

async function openWorkspace(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
}

function nodeRow(page: Page, name: RegExp): Locator {
  return page.locator(".radio-rows").getByRole("button", { name });
}

const readings = (page: Page): Locator =>
  selectionPanel(page).getByRole("region", {
    name: "Newest readings",
    exact: true,
  });

async function dataPath(row: Locator): Promise<string> {
  const id = await row.getAttribute("data-node-id");
  if (!id) throw new Error("The node row has no identity");
  return `/api/v1/nodes/${encodeURIComponent(id)}/data`;
}

test("loads the pages of a radio, a link, and a packet only when each one opens", async ({
  page,
}) => {
  const assets = recordRequests(page, detailAssets);
  const reads = recordRequests(page, nodeData);
  let releaseModule: () => void = () => {};
  const moduleGate = new Promise<void>((resolveGate) => {
    releaseModule = resolveGate;
  });
  await page.route(radioModule, async (route) => {
    await moduleGate;
    await route.continue();
  });

  await openWorkspace(page, "/map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  expect(assets).toEqual([]);

  await openView(page, "Links");
  await page
    .getByRole("table", { name: "Links between two radios" })
    .getByRole("button")
    .first()
    .click();
  await expect(selectionHeading(page)).toBeFocused();
  expect(assets).toEqual([]);
  await expect(await openInspector(page)).toContainText("Known from");
  expect(assets.filter((path) => !linkModule.test(path))).toEqual([]);
  expect(assets.length).toBeGreaterThan(0);

  assets.length = 0;
  await openView(page, "Traffic");
  await openMapOptions(page);
  await page.locator(".mesh-traffic button[data-packet-id]").first().click();
  await expect(selectionHeading(page)).toBeFocused();
  await expect(selectionPanel(page)).toContainText("Heard");
  expect(assets.filter((path) => !packetModule.test(path))).toEqual([]);
  expect(assets.length).toBeGreaterThan(0);
  expect(reads).toEqual([]);

  assets.length = 0;
  await openView(page, "Nodes");
  await nodeRow(page, /Fixture Ridge/).click();
  const heading = selectionHeading(page);
  await expect(heading).toBeFocused();
  // The page of a radio needs none of the other pages.
  await expect(selectionPanel(page)).toContainText("Last heard");
  await openInspector(page);
  expect(assets).toEqual([]);
  await openRadioPage(page, "Details");
  await expect(heading).toBeFocused();
  await expect(selectionPanel(page)).toContainText("Loading Details…");
  // These requests also prove that the patterns match the real build.
  await expect
    .poll(() => assets.some((path) => radioModule.test(path)))
    .toBe(true);
  expect(reads).toEqual([]);

  releaseModule();
  await expect(readings(page)).toBeVisible();
  // The page that arrives does not move the focus.
  await expect(heading).toBeFocused();
  await expect.poll(() => reads.length).toBe(1);
});

test("announces a page that could not load, keeps the radio usable, and recovers on retry", async ({
  page,
}) => {
  const reads = recordRequests(page, nodeData);
  let failDownload = true;
  await page.route(radioModule, async (route) => {
    if (failDownload) await route.abort("failed");
    else await route.continue();
  });

  await openWorkspace(page, "/nodes");
  const ridge = nodeRow(page, /Fixture Ridge/);
  const heading = selectionHeading(page);
  await ridge.click();
  const panel = await openRadioPage(page, "Details");
  const feature = panel.getByRole("region", { name: "Details", exact: true });
  await expect(feature.getByRole("alert")).toContainText(
    "Check the connection, and try again.",
  );
  await expect(heading).toBeFocused();
  expect(reads).toEqual([]);

  await backLink(page).click();
  await expect(heading).toHaveText("Fixture Ridge");
  await expect(panel).toContainText("Last heard");
  await backLink(page).click();
  await expect(panel).toHaveCount(0);
  await expect(ridge).toBeFocused();

  await ridge.click();
  await openRadioPage(page, "Details");
  await expect(feature.getByRole("alert")).toContainText(
    "Check the connection, and try again.",
  );
  failDownload = false;
  await feature.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(readings(page)).toBeVisible();
  await expect(
    feature.getByText("Details could not load", { exact: true }),
  ).toHaveCount(0);
  await expect.poll(() => reads.length).toBe(1);
});

test("keeps the position draft and modules while workspace refreshes update the selected node", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let cursor = "synthetic-details:1";
  let reason = "latest";
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    await route.fulfill({
      response,
      json: {
        ...payload,
        cursor,
        nodes: payload.nodes.map((node) => ({
          ...node,
          position_selection_reason: reason,
        })),
      },
    });
  });
  const assets = recordRequests(page, detailAssets);
  const reads = recordRequests(page, nodeData);

  await openWorkspace(page, "/nodes");
  await nodeRow(page, /Fixture Ridge/).click();
  const position = await openRadioPage(page, "Place on the map");
  await expect(position).toContainText("The radio reported this place itself.");
  const latitude = position.getByLabel("Latitude", { exact: true });
  await latitude.fill("12.5");
  // The marker exists only on this element, so a remounted form would lose it.
  await latitude.evaluate((element) => {
    element.setAttribute("data-mount-marker", "original");
  });
  const loadedAssets = assets.length;
  expect(loadedAssets).toBeGreaterThan(0);

  // New facts about the radio reach the page that is open.
  reason = "retained_finer";
  await refreshObservations(page);
  await expect(position).toContainText(
    "BunnyUI shows an earlier, more exact one",
  );
  await expect(latitude).toHaveAttribute("data-mount-marker", "original");
  await expect(latitude).toHaveValue("12.5");

  cursor = "synthetic-details:2";
  await refreshObservations(page);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    cursor,
  );
  await expect(latitude).toHaveAttribute("data-mount-marker", "original");
  await expect(latitude).toHaveValue("12.5");
  expect(assets).toHaveLength(loadedAssets);
  expect(reads).toEqual([]);

  // Readings are read again only when something new was recorded.
  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await openRadioPage(page, "Details");
  await expect.poll(() => reads.length).toBe(1);
  await expect(readings(page)).not.toContainText("Loading");
  // Each page of a radio loads once, when it opens.
  const openedAssets = assets.length;
  expect(openedAssets).toBeGreaterThan(loadedAssets);
  reason = "latest";
  await refreshObservations(page);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    cursor,
  );
  expect(reads).toHaveLength(1);
  cursor = "synthetic-details:3";
  await refreshObservations(page);
  await expect.poll(() => reads.length).toBe(2);
  expect(assets).toHaveLength(openedAssets);
});

test("aborts the previous node's metadata read and reuses the loaded modules for the next node", async ({
  page,
}) => {
  await openWorkspace(page, "/nodes");
  const ridge = nodeRow(page, /Fixture Ridge/);
  const repeater = nodeRow(page, /Fixture Repeater/);
  const ridgePath = await dataPath(ridge);
  const repeaterPath = await dataPath(repeater);
  let releaseRidge: () => void = () => {};
  const ridgeGate = new Promise<void>((resolveGate) => {
    releaseRidge = resolveGate;
  });
  await page.route(
    (url) => url.pathname === ridgePath,
    async (route) => {
      await ridgeGate;
      await route.continue();
    },
  );
  const assets = recordRequests(page, detailAssets);
  const reads = recordRequests(page, nodeData);

  await ridge.click();
  await openRadioPage(page, "Details");
  await expect(readings(page)).toContainText("Loading the readings…");
  await expect.poll(() => reads).toEqual([ridgePath]);
  const loadedAssets = assets.length;

  const aborted = page.waitForEvent(
    "requestfailed",
    (request) => new URL(request.url()).pathname === ridgePath,
  );
  await backLink(page).click();
  await aborted;
  await backLink(page).click();
  await repeater.click();
  await openRadioPage(page, "Details");
  releaseRidge();
  await expect(selectionPanel(page)).toContainText("fixture-repeater");
  await expect(readings(page)).not.toContainText("Loading");
  await expect.poll(() => reads).toEqual([ridgePath, repeaterPath]);
  expect(assets).toHaveLength(loadedAssets);
});

test("finishes a slow node metadata read while newer workspace cursors coalesce", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let cursor = "synthetic-slow-details:1";
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), cursor },
    });
  });
  await openWorkspace(page, "/nodes");
  const ridge = nodeRow(page, /Fixture Ridge/);
  const path = await dataPath(ridge);
  let release: () => void = () => {};
  const gate = new Promise<void>((resolveGate) => {
    release = resolveGate;
  });
  const reads = recordRequests(page, nodeData);
  const failures: string[] = [];
  page.on("requestfailed", (request) => {
    if (new URL(request.url()).pathname === path) failures.push(request.url());
  });
  let first = true;
  await page.route(
    (url) => url.pathname === path,
    async (route) => {
      if (first) {
        first = false;
        await gate;
      }
      await route.continue();
    },
  );
  try {
    await ridge.click();
    await openRadioPage(page, "Details");
    await expect.poll(() => reads.length).toBe(1);
    for (const sequence of [2, 3, 4]) {
      cursor = `synthetic-slow-details:${sequence}`;
      await refreshObservations(page);
      await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
        "data-cursor",
        cursor,
      );
    }
    expect(reads).toHaveLength(1);
    expect(failures).toEqual([]);
    const response = page.waitForResponse(
      (result) => new URL(result.url()).pathname === path,
    );
    release();
    await response;
    await expect(readings(page)).not.toContainText("Loading");
    await expect.poll(() => reads.length).toBe(2);
    expect(failures).toEqual([]);
  } finally {
    release();
  }
});
