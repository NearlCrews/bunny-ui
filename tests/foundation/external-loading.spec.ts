import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Identity,
  Snapshot,
} from "../../contracts/foundation-client/types.gen";
import {
  backLink,
  openAdvanced,
  openSettings,
  openView,
  refreshObservations,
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

const accessModule = /\/assets\/Access-[^/]+\.js$/;
const pluginsModule = /\/assets\/Plugins-[^/]+\.js$/;
const catalogModule = /\/assets\/CatalogPage-[^/]+\.js$/;
const accessInventory = /^\/api\/v1\/auth\/(credentials|audit)$/;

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
  // The component catalog opens in its own window.
  page.context().on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pattern.test(pathname)) paths.push(pathname);
  });
  return paths;
}

/** Keep snapshot and event traffic in the page, where routes can observe it. */
async function disableSharedWorker(page: Page): Promise<void> {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
}

test("opens the initial map without requesting the Access, Plugins, or Catalog modules", async ({
  page,
}) => {
  const access = recordRequests(page, accessModule);
  const plugins = recordRequests(page, pluginsModule);
  const catalog = recordRequests(page, catalogModule);

  await page.goto("/");
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  expect({ access, plugins, catalog }).toEqual({
    access: [],
    plugins: [],
    catalog: [],
  });

  // Each later navigation also proves that its pattern matches the real build.
  await openSettings(page, "Plugins");
  await expect(page.getByRole("list", { name: "Plugins" })).toContainText(
    "bunnyui.fixture",
  );
  expect(plugins.length).toBeGreaterThan(0);
  expect(access).toEqual([]);
  expect(catalog).toEqual([]);

  await openSettings(page, "Sharing and access");
  await expect(
    page.getByRole("link", { name: "New API key", exact: true }),
  ).toBeVisible();
  expect(access.length).toBeGreaterThan(0);
  expect(catalog).toEqual([]);

  // The catalog opens its own window, so an open form stays where it is.
  await openSettings(page, "Plugins");
  await openAdvanced(page);
  const opened = page.context().waitForEvent("page");
  await page.getByRole("link", { name: /^Component catalog/ }).click();
  const window = await opened;
  await expect(
    window.getByRole("heading", {
      name: "The workspace, consistently built",
      exact: true,
    }),
  ).toBeVisible();
  expect(catalog.length).toBeGreaterThan(0);
});

test("announces a failed Plugins module and recovers on retry with one mount", async ({
  page,
}) => {
  const inventory = recordRequests(page, /^\/api\/v1\/plugins$/);
  let moduleRequests = 0;
  let failDownload = true;
  let releaseRetry: () => void = () => {};
  const retryGate = new Promise<void>((resolveGate) => {
    releaseRetry = resolveGate;
  });
  await page.route(pluginsModule, async (route) => {
    moduleRequests += 1;
    if (failDownload) await route.abort("failed");
    else {
      await retryGate;
      await route.continue();
    }
  });

  await page.goto("/nodes");
  await expect(
    page.getByRole("heading", { name: "All radios", exact: true }),
  ).toBeVisible();
  expect(moduleRequests).toBe(0);
  await openSettings(page, "Plugins");

  const feature = page.getByRole("region", {
    name: "Plugins",
    exact: true,
  });
  await expect(feature).toHaveCount(1);
  await expect(feature.getByRole("alert")).toContainText(
    "Check the connection, and try again.",
  );
  await expect(backLink(page)).toBeVisible();
  expect(inventory).toEqual([]);
  const failedRequests = moduleRequests;
  expect(failedRequests).toBeGreaterThan(0);

  failDownload = false;
  await feature
    .getByRole("button", {
      name: "Try again",
      exact: true,
    })
    .click();
  await expect(feature.getByRole("status")).toHaveText("Loading Plugins…");
  await expect(feature).toBeFocused();
  releaseRetry();

  await expect(feature.getByRole("list", { name: "Plugins" })).toContainText(
    "bunnyui.fixture",
  );
  await expect(
    feature.getByRole("heading", { name: "Plugins", exact: true }),
  ).toBeFocused();
  await expect(feature.getByRole("alert")).toHaveCount(0);
  expect(moduleRequests).toBeGreaterThan(failedRequests);
  expect(inventory).toHaveLength(1);
});

test("keeps the loaded Access form mounted while snapshots and identity refresh", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let collection: "stopped" | "collecting" | null = null;
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Snapshot;
    if (!collection) {
      await route.fulfill({ response, json: payload });
      return;
    }
    const sources: Snapshot["sources"] = [
      {
        id: "loading-source",
        name: "Synthetic radio",
        protocol: "meshtastic",
        state: collection === "stopped" ? "disabled" : "connected",
        capabilities: ["observe"],
      },
    ];
    await route.fulfill({
      response,
      json: { ...payload, fixture: false, sources },
    });
  });
  const modules = recordRequests(page, accessModule);
  const inventory = recordRequests(page, accessInventory);

  await page.goto("/settings/access");
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  const name = page.getByLabel("Name of the key", { exact: true });
  await expect(name).toBeVisible();
  await expect(page.locator(".connection-notice")).toHaveAttribute(
    "data-collection-state",
    "replay",
  );
  await name.fill("unsaved loading draft");
  // The marker exists only on this element, so a remounted form would lose it.
  await name.evaluate((element) => {
    element.setAttribute("data-mount-marker", "original");
  });
  const initialModules = modules.length;
  const initialInventory = inventory.length;
  expect(initialModules).toBeGreaterThan(0);
  expect(initialInventory).toBe(1);

  for (const next of ["stopped", "collecting"] as const) {
    collection = next;
    const identity = page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/v1/auth/me",
    );
    await refreshObservations(page);
    expect((await identity).status()).toBe(200);
    await expect(page.locator(".connection-notice")).toHaveAttribute(
      "data-collection-state",
      next,
    );
    await expect(name).toHaveAttribute("data-mount-marker", "original");
    await expect(name).toHaveValue("unsaved loading draft");
  }
  expect(modules).toHaveLength(initialModules);
  expect(inventory).toHaveLength(initialInventory);
});

test("does not mount Access or fetch its inventory after leaving a pending module", async ({
  page,
}) => {
  let releaseModule: () => void = () => {};
  const moduleGate = new Promise<void>((resolveGate) => {
    releaseModule = resolveGate;
  });
  const inventory = recordRequests(page, accessInventory);
  await page.route(accessModule, async (route) => {
    await moduleGate;
    await route.continue();
  });

  await page.goto("/nodes");
  await expect(
    page.getByRole("heading", { name: "All radios", exact: true }),
  ).toBeVisible();
  await openSettings(page, "Sharing and access");
  await expect(
    page.getByRole("status").filter({ hasText: "Loading Sharing and access…" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Sharing and access", exact: true }),
  ).toBeFocused();
  await openView(page, "Nodes");
  await expect(
    page.getByRole("heading", { name: "All radios", exact: true }),
  ).toBeVisible();

  const loaded = page.waitForResponse((response) =>
    accessModule.test(new URL(response.url()).pathname),
  );
  releaseModule();
  const compiled = await loaded;
  expect(compiled.status()).toBe(200);
  await compiled.finished();
  // Resolving the same module here proves that the abandoned import settled.
  await page.evaluate(async (url) => {
    await import(url);
  }, compiled.url());
  await expect(
    page.getByRole("link", { name: "New API key", exact: true }),
  ).toHaveCount(0);
  expect(inventory).toEqual([]);

  await openSettings(page, "Sharing and access");
  await expect(
    page.getByRole("link", { name: "New API key", exact: true }),
  ).toBeVisible();
  // What happened in the last 24 hours is read only when somebody asks.
  await expect
    .poll(() => inventory)
    .toEqual([expect.stringContaining("/api/v1/auth/credentials")]);
  await openAdvanced(page);
  await expect.poll(() => inventory.length).toBe(2);
});

test("denies Access without admin permission before requesting its module", async ({
  page,
}) => {
  const modules = recordRequests(page, accessModule);
  const inventory = recordRequests(page, accessInventory);
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: ["observe:read"] },
    });
  });
  await page.goto("/settings/access");
  await expect(
    page.getByText("Only an administrator can see this page.", {
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.locator("#page-heading")).toHaveCount(1);
  expect(modules).toEqual([]);
  expect(inventory).toEqual([]);
});

test("recovers the Catalog module offline and keeps its source examples working", async ({
  page,
}) => {
  await disableSharedWorker(page);
  const applicationRequests = recordRequests(page, /^\/api\//);
  const settingsModules = [
    recordRequests(page, accessModule),
    recordRequests(page, pluginsModule),
  ];
  let failDownload = true;
  await page.route(catalogModule, async (route) => {
    if (failDownload) await route.abort("failed");
    else await route.continue();
  });

  await page.goto("/catalog");
  const catalog = page.getByRole("region", {
    name: "Component catalog",
    exact: true,
  });
  await expect(catalog.getByRole("alert")).toContainText(
    "Check the connection, and try again.",
  );
  failDownload = false;
  await catalog
    .getByRole("button", {
      name: "Try again",
      exact: true,
    })
    .click();
  await expect(
    catalog.getByRole("heading", {
      name: "The workspace, consistently built",
      exact: true,
    }),
  ).toBeFocused();
  await expect(page.locator("#page-heading")).toHaveCount(1);

  const connection = catalog.getByRole("region", {
    name: "Connection design reference",
    exact: true,
  });
  await connection.locator("#catalog-source-kind").selectOption({ index: 1 });
  const example = connection.getByTestId("catalog-source");
  const before = await example.textContent();
  await connection.locator("#catalog-source-state").selectOption({ index: 2 });
  await expect(example).not.toHaveText(before ?? "");

  expect(applicationRequests).toEqual([]);
  expect(settingsModules).toEqual([[], []]);
});

test("loads Traffic and Links only when their views open", async ({ page }) => {
  const links = recordRequests(page, /\/assets\/MeshLinks-[^/]+\.js$/);
  const traffic = recordRequests(page, /\/assets\/MeshTraffic-[^/]+\.js$/);
  await page.goto("/map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  expect(links).toEqual([]);
  expect(traffic).toEqual([]);
  await openView(page, "Nodes");
  expect(links).toEqual([]);
  expect(traffic).toEqual([]);
  await openView(page, "Traffic");
  await expect(
    page.getByRole("heading", { name: "Traffic", exact: true }),
  ).toBeVisible();
  await expect(page.getByTestId("mesh-traffic-chart")).toBeVisible();
  expect(links).toEqual([]);
  expect(traffic).toHaveLength(1);
  await openView(page, "Links");
  await expect.poll(() => links.length).toBe(1);
});

const emptyClaim =
  /\bno [a-z ]{3,40} (?:yet|configured|available|registered|recorded|returned)\b|nothing needs a look|newest version|has no updates/gi;

/** Record every empty or all-clear text that the page shows at any time. */
async function recordEmptyClaims(page: Page): Promise<() => Promise<string[]>> {
  await page.addInitScript((source) => {
    const claims = new Set<string>();
    Object.assign(window, { emptyClaims: claims });
    const collect = (): void => {
      const labels = [...document.querySelectorAll("[aria-label]")].map(
        (element) => element.getAttribute("aria-label"),
      );
      const text = [document.body?.textContent, ...labels]
        .join("\n")
        .replace(/[^\S\n]+/g, " ");
      for (const [claim] of text.matchAll(new RegExp(source, "gi")))
        claims.add(claim);
    };
    new MutationObserver(collect).observe(document, {
      attributes: true,
      characterData: true,
      childList: true,
      subtree: true,
    });
  }, emptyClaim.source);
  return () =>
    page.evaluate(() => [
      ...(window as unknown as { emptyClaims: Set<string> }).emptyClaims,
    ]);
}

test("shows no empty or all-clear text in any view while its reads fail", async ({
  page,
}) => {
  await disableSharedWorker(page);
  const claims = await recordEmptyClaims(page);
  let pending = 0;
  let failed = 0;
  await page.route("**/api/v1/**", async (route) => {
    const { pathname } = new URL(route.request().url());
    if (/\/(auth\/me|setup\/status)$/.test(pathname)) return route.fallback();
    pending += 1;
    failed += 1;
    await route.fulfill({
      status: 503,
      json: { code: "unavailable", detail: "The service is unavailable." },
    });
    pending -= 1;
  });
  for (const path of [
    "/map",
    "/settings",
    "/settings/alerts",
    "/settings/alerts/new",
    "/links",
    "/topology",
    "/traffic",
    "/nodes",
    "/rules",
    "/sources",
    "/sources/add",
    "/sources/settings",
    "/sources/settings/channels",
    "/messages",
    "/analysis",
    "/analysis/facts",
    "/settings/analysis",
    "/settings/access",
    "/settings/account/browsers",
    "/settings/messages",
    "/settings/updates",
    "/settings/storage",
    "/settings/plugins",
  ]) {
    await test.step(path, async () => {
      failed = 0;
      await page.goto(path);
      // The attention read is one of them. Each view also has its own reads.
      await expect.poll(() => failed).toBeGreaterThan(1);
      await expect.poll(() => pending).toBe(0);
      await expect(page.locator("main")).not.toHaveText("");
      expect.soft(await claims(), path).toEqual([]);
    });
  }

  // A read that found nothing shows the text, so the recorder works.
  await page.route("**/api/v1/attention", (route) =>
    route.fulfill({ json: { items: [], total: 0, alerts_offer: false } }),
  );
  await page.goto("/settings/alerts");
  await expect.poll(claims).toContain("Nothing needs a look");
});
