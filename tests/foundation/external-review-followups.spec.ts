import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import {
  mapOptions,
  openMapOptions,
  selectionPanel,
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

async function openCanvas(page: Page, path = "/map"): Promise<void> {
  await page.goto(path);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
}

/** Reach a control through the real tab order. */
async function tabTo(
  page: Page,
  target: Locator,
  key: "Tab" | "Shift+Tab" = "Tab",
): Promise<void> {
  for (let step = 0; step < 80; step += 1) {
    await page.keyboard.press(key);
    if (await target.evaluate((item) => item === document.activeElement))
      return;
  }
  throw new Error(`${key} did not reach the expected control`);
}

async function expectOpen(popover: Locator, open: boolean): Promise<void> {
  if (open) await expect(popover).toHaveAttribute("open", "");
  else await expect(popover).not.toHaveAttribute("open", "");
}

async function openWithKeyboard(page: Page, popover: Locator): Promise<void> {
  await popover.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expectOpen(popover, true);
}

for (const { width, height } of [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
])
  test(`gives each Escape to one layer at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openCanvas(
      page,
      "/topology?selected_kind=node&selected=fixture-ridge",
    );
    const selection = selectionPanel(page);
    await expect(selection).toBeVisible();
    const tools = page.getByLabel("Graph tools", { exact: true });
    if (width === 390) {
      await tools.focus();
      await page.keyboard.press("Enter");
    }
    const pan = page.locator(".renderer-controls details");
    await openWithKeyboard(page, pan);

    await page.keyboard.press("Escape");
    await expectOpen(pan, false);
    await expect(pan.locator("summary")).toBeFocused();
    await expect(selection).toBeVisible();

    if (width === 390) {
      await page.keyboard.press("Escape");
      await expect(tools).toBeFocused();
      await expect(pan).toBeHidden();
      await expect(selection).toBeVisible();
    }
    await page.keyboard.press("Escape");
    await expect(selection).toHaveCount(0);
    // The address opened the radio, and the list has a row for it.
    await expect(
      page.locator('.mesh-page-list [data-node-id="fixture-ridge"]'),
    ).toBeFocused();
    await expect(page).toHaveURL("/topology");
  });

for (const { width, height } of [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
]) {
  test(`closes the pan controls with Escape and outside presses at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    await openCanvas(page, "/topology");
    const pan = page.locator(".renderer-controls details");
    const panSummary = pan.locator("summary");
    const panLeft = page.getByRole("button", {
      name: "Pan graph left",
      exact: true,
    });

    await openWithKeyboard(page, pan);
    await expect(panLeft).toBeEnabled();
    await tabTo(page, panLeft);
    await page.keyboard.press("Escape");
    await expectOpen(pan, false);
    await expect(panSummary).toBeFocused();

    // Neighboring view controls stay usable while the pan controls are open.
    await page.keyboard.press("Space");
    await expectOpen(pan, true);
    await page.getByRole("button", { name: "Show all", exact: true }).click();
    await expect(page.getByTestId("renderer-announcement")).toHaveText(
      "The graph shows all radios.",
    );
    await expectOpen(pan, true);
    await page.locator("#page-heading").click();
    await expectOpen(pan, false);
  });
}

test("claims a retained result only after a workspace result has loaded", async ({
  page,
}) => {
  let failing = true;
  await page.route("**/api/v1/workspace*", async (route) => {
    if (!failing) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 503,
      contentType: "application/problem+json",
      json: {
        status: 503,
        code: "storage_unavailable",
        detail: "Observations are temporarily unavailable.",
        request_id: "followup-load",
        errors: [],
      },
    });
  });
  await page.goto("/map");
  const status = page.locator(".mesh-query-status");
  await expect(status).toHaveText("BunnyUI could not load the radios.");
  await expect(
    page.getByText("BunnyUI could not load the radios", { exact: true }),
  ).toBeVisible();
  await expect(page.getByTestId("renderer-surface")).toHaveCount(0);

  failing = false;
  await page.getByRole("button", { name: "Try again", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("renderer-surface")).toBeVisible();
  await expect(status).toHaveText("");
  await expect(page.locator("#page-heading")).toBeFocused();

  failing = true;
  await openMapOptions(page);
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect(status).toHaveText(
    "BunnyUI could not refresh. You still see the last result.",
  );
  await expect(
    page.getByText("BunnyUI could not refresh", { exact: true }),
  ).toBeVisible();
  await expect(page.getByTestId("renderer-surface")).toBeVisible();
});

test("keeps keyboard focus when Clear filters removes itself", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const filtersSummary = mapOptions(page).locator("summary");
  for (const key of ["Enter", "Space"]) {
    await openCanvas(page, "/map?protocol=meshcore");
    const reset = page.getByRole("button", {
      name: "Clear filters",
      exact: true,
    });
    await filtersSummary.focus();
    await tabTo(page, reset);
    await page.keyboard.press(key);
    await expect(reset).toHaveCount(0);
    await expect(page.locator("#page-heading")).toBeFocused();
    expect(new URL(page.url()).searchParams.has("protocol")).toBe(false);
  }
});

test("retains keyboard focus when clearing an empty-result notice removes its action", async ({
  page,
}) => {
  await openCanvas(page);
  await openMapOptions(page);
  await page
    .getByRole("combobox", { name: "Radio", exact: true })
    .fill("no-fixture-matches-this-filter");
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  const notice = page.locator(".mesh-workspace-notice");
  const clear = notice.getByRole("button", {
    name: "Clear filters",
    exact: true,
  });
  await expect(clear).toBeVisible();
  await clear.focus();
  await page.keyboard.press("Space");
  await expect(clear).toHaveCount(0);
  await expect(page.locator("#page-heading")).toBeFocused();
});

for (const { width, height } of [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
]) {
  test(`keeps focus in the selection when clearing its filters at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    await openCanvas(
      page,
      "/map?protocol=meshcore&selected_kind=node&selected=fixture-ridge",
    );
    const inspector = selectionPanel(page);
    const heading = inspector.locator("#mesh-inspector-heading");
    await expect(heading).toHaveText("Not in this view");
    const clear = inspector.getByRole("button", {
      name: "Clear filters",
      exact: true,
    });
    // Hold the result to check focus before and after it replaces the heading.
    let release = (): void => undefined;
    const held = new Promise<void>((resolveHeld) => {
      release = resolveHeld;
    });
    await page.route("**/api/v1/workspace*", async (route) => {
      await held;
      await route.fallback();
    });
    try {
      await clear.focus();
      await page.keyboard.press("Space");
      await expect(clear).toHaveCount(0);
      await expect(heading).toHaveText("Not in this view");
      await expect(heading).toBeFocused();
    } finally {
      release();
    }
    await expect(heading).toHaveText("Fixture Ridge");
    await expect(heading).toBeFocused();
  });
}
