import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type {
  Snapshot,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import { expectAccessible, expectReflow, withPermissions } from "./page-checks";
import { leaveWithDraft } from "./radio-mesh";
import {
  backLink,
  openMapOptions,
  openPlace,
  openRadioPage,
  openSettings,
  openView,
  radioRow,
  refreshExpiredSession,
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

async function openMap(page: Page, path = "/map"): Promise<void> {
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

async function box(target: Locator) {
  const found = await target.boundingBox();
  if (!found) throw new Error("The element must be visible");
  return {
    ...found,
    right: found.x + found.width,
    bottom: found.y + found.height,
  };
}

const panel = (page: Page) => page.locator("#main");
const places = (page: Page) =>
  page.getByRole("navigation", { name: "Main", exact: true });
const ridge = (page: Page) => radioRow(page, /Fixture Ridge/);

for (const size of [
  { width: 1280, height: 800 },
  { width: 1440, height: 900 },
  { width: 768, height: 900 },
])
  test(`fills the window with the map and lays one panel over it at ${size.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await openMap(page);
    expect(await page.locator(".renderer-canvas").boundingBox()).toEqual({
      x: 0,
      y: 0,
      ...size,
    });
    const shown = await box(panel(page));
    expect(shown).toMatchObject({ x: 18, y: 18, width: 384 });
    expect(shown.bottom).toBeLessThanOrEqual(size.height - 18);
    await expect(places(page).getByRole("link")).toHaveText([
      "Map",
      "Messages",
      "Ask",
      "Settings",
    ]);
    await expect(page.locator("header, table")).toHaveCount(0);

    // The buttons of the map stand at the lower trailing corner.
    const controls = await box(page.locator(".renderer-controls"));
    expect(size.width - controls.right).toBeLessThanOrEqual(24);
    expect(controls.y).toBeGreaterThan(size.height / 2);
    await expectAccessible(page);

    await openSettings(page, "Traffic");
    const wide = await box(panel(page));
    expect(wide.width).toBe(Math.min(760, size.width - 36));
    await expect(places(page)).toHaveCount(0);
    await expect(backLink(page)).toHaveText("Settings");
    await expectReflow(page);
  });

test("shows one line only while something of the person's own does not work", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  const radio = (id: string, state: string): Snapshot["sources"][number] => ({
    id,
    name: `Radio ${id}`,
    protocol: "meshtastic",
    state,
    capabilities: ["observe"],
  });
  let fixture = true;
  let sources = [radio("one", "connected")];
  let work = 0;
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Snapshot;
    await route.fulfill({
      response,
      json: { ...payload, fixture, sources, quarantined_work: work },
    });
  });
  await openMap(page);
  const notice = page.locator(".connection-notice");
  await expect(notice).toContainText(
    "Demonstration with fictional data. No radio is connected.",
  );
  await expectAccessible(page);

  const states: Array<[Snapshot["sources"], string, string]> = [
    [
      [
        radio("one", "connected"),
        radio("two", "upstream_unavailable"),
        radio("three", "unknown"),
      ],
      "Radio two is disconnected",
      "Help me fix it",
    ],
    [
      [
        radio("one", "upstream_unavailable"),
        radio("two", "upstream_unavailable"),
      ],
      "2 connections are lost",
      "Help me fix it",
    ],
    [
      [radio("one", "disabled")],
      "Your connections are turned off",
      "Open Connections",
    ],
  ];
  fixture = false;
  for (const [next, text, action] of states) {
    sources = next;
    await refreshObservations(page);
    await expect(notice).toContainText(text);
    await expect(
      notice.getByRole("link", { name: action, exact: true }),
    ).toHaveAttribute("href", "/sources");
  }
  // A processing problem says what is wrong, also beside a source problem.
  work = 12;
  sources = [radio("one", "upstream_unavailable")];
  await refreshObservations(page);
  await expect(notice).toContainText(
    "BunnyUI keeps trying. 12 records could not be processed.",
  );
  sources = [radio("one", "connected")];
  await refreshObservations(page);
  await expect(notice).toContainText("Storage has a problem.");
  await expect(notice).toContainText("12 records could not be processed.");
  await expect(
    notice.getByRole("link", { name: "Open Storage", exact: true }),
  ).toHaveAttribute("href", "/settings/storage");
  work = 0;
  await refreshObservations(page);
  await expect(notice).toHaveText("");
  await openPlace(page, "Settings");
  await expect(page.locator('#main .link-row[href="/sources"]')).toContainText(
    "Working",
  );
});

test("reaches every page from Settings, and Back leads there again", async ({
  page,
}) => {
  test.setTimeout(60_000);
  await page.goto("/settings");
  for (const name of [
    "Connections",
    "Alerts",
    "Phone app",
    "Appearance",
    "Account",
    "Traffic",
    "Links",
    "Topology",
    "Rules",
    "Storage",
    "AI and weather",
    "Sharing and access",
    "Plugins",
  ] as const)
    await test.step(name, async () => {
      await openSettings(page, name);
      await expect(page).toHaveTitle(`${name} · BunnyUI`);
      await expect(page.locator("#page-heading")).toBeFocused();
      await expect(backLink(page)).toHaveText("Settings");
      await expect(page.locator('[data-boundary-state="failed"]')).toHaveCount(
        0,
      );
    });
  await backLink(page).click();
  await expect(page).toHaveURL("/settings");
  // The section stays as the person left it.
  await expect(page.locator("#main details.advanced")).toHaveAttribute(
    "open",
    "",
  );
});

for (const size of [
  { width: 1440, height: 900 },
  { width: 320, height: 800 },
])
  test(`minimizes and restores the panel at ${size.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await openMap(page);
    await openPlace(page, "Settings");
    const advanced = page.locator("#main details.advanced");
    await advanced.locator("summary").click();
    await expect(advanced).toHaveAttribute("open", "");
    const minimize = page.getByRole("button", {
      name: "Hide menu",
    });
    const restore = page.getByRole("button", {
      name: "Show menu",
    });
    const mapArea = page.locator(".renderer-clear");
    const covered = await box(mapArea);
    await minimize.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#main")).toBeHidden();
    await expect(restore).toBeFocused();
    await expect(page).toHaveURL(/\/settings$/);
    await expect
      .poll(async () => {
        const clear = await box(mapArea);
        return clear.width * clear.height;
      })
      .toBeGreaterThan(covered.width * covered.height);
    await expectAccessible(page);
    await page.keyboard.press("Enter");
    await expect(minimize).toBeFocused();
    await expect(advanced).toHaveAttribute("open", "");
    await expectReflow(page);
  });

for (const size of [
  { width: 390, height: 844 },
  { width: 320, height: 800 },
])
  test(`gives a phone of ${size.width}px a sheet with two heights`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await openMap(page);
    const half = await box(panel(page));
    expect(half).toMatchObject({ x: 8, width: size.width - 16 });
    expect(size.height - half.bottom).toBeCloseTo(8, 0);
    expect(half.y).toBeCloseTo(size.height * 0.44, 0);
    const controls = page.locator(".renderer-controls");
    expect((await box(controls)).bottom).toBeLessThanOrEqual(half.y);
    expect(
      (await box(page.locator(".maplibregl-ctrl-bottom-right"))).bottom,
    ).toBeLessThanOrEqual(half.y + 1);
    for (const target of [
      ...(await places(page).getByRole("link").all()),
      ...(await controls.locator("summary, button:visible").all()),
    ])
      expect((await box(target)).height).toBeGreaterThanOrEqual(44);
    await expectAccessible(page);

    const more = page.getByRole("button", {
      name: "Show more of this panel",
      exact: true,
    });
    const less = page.getByRole("button", {
      name: "Show more of the map",
      exact: true,
    });
    await more.focus();
    await page.keyboard.press("Enter");
    await expect(less).toBeFocused();
    expect((await box(panel(page))).y).toBeCloseTo(70, 0);
    await expect(controls).toBeHidden();
    await expectAccessible(page);

    const handle = await box(less);
    const x = handle.x + handle.width / 2;
    const y = handle.y + handle.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x, y + 200, { steps: 4 });
    await page.mouse.up();
    await expect(more).toBeVisible();
    expect((await box(panel(page))).y).toBeCloseTo(half.y, 0);

    // The browser's Back closes a radio, and leaves the height alone.
    await more.click();
    await ridge(page).click();
    await expect(selectionPanel(page)).toBeVisible();
    await page.goBack();
    await expect(selectionPanel(page)).toHaveCount(0);
    await expect(less).toBeVisible();
    await less.click();

    // A page with a table starts at the full height.
    await openSettings(page, "Links");
    await expect(less).toBeVisible();
    await expectReflow(page);
  });

test("lets a short window show the sheet or the map", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  await openMap(page);
  await expect(places(page)).toBeVisible();
  await expect(ridge(page)).toBeHidden();
  expect((await box(panel(page))).y).toBeGreaterThan(256);
  expect(
    (await box(page.locator(".renderer-controls"))).bottom,
  ).toBeLessThanOrEqual((await box(panel(page))).y);

  await openPlace(page, "Settings");
  expect((await box(panel(page))).y).toBeCloseTo(8, 0);
  await expectAccessible(page);
  await openPlace(page, "Map");
  expect((await box(panel(page))).y).toBeGreaterThan(256);
  await page
    .getByRole("button", { name: "Show more of this panel", exact: true })
    .click();
  await expect(ridge(page)).toBeVisible();

  // A wide window has room for both.
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(ridge(page)).toBeVisible();
  expect((await box(panel(page))).width).toBe(384);
  await expectReflow(page);
});

test("names the page only when it is known who uses it", async ({
  page,
  context,
}) => {
  let answer = (): void => undefined;
  const held = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.route("**/api/v1/auth/me", async (route) => {
    await held;
    await route.continue();
  });
  await page.goto("/map");
  // A screen reader says the title first, so it must not ask to sign in.
  await expect(page.getByText("One moment…")).toBeVisible();
  await expect(page).toHaveTitle("BunnyUI");
  answer();
  await expect(page).toHaveTitle("Map · BunnyUI");
  await context.clearCookies();
  await page.reload();
  await expect(page).toHaveTitle("Sign in · BunnyUI");
});

test("skips to the content and to the radios", async ({ page }) => {
  await openMap(page);
  await page.keyboard.press("Tab");
  await expect(
    page.getByRole("link", { name: "Skip to content", exact: true }),
  ).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(
    page.getByRole("link", { name: "Skip to the radios", exact: true }),
  ).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#mesh-node-list-anchor")).toBeFocused();
});

test("opens a radio in the panel, keeps the map still, and returns to its row", async ({
  page,
}) => {
  await openMap(page);
  await page
    .getByTestId("renderer-surface")
    .evaluate((surface) => surface.setAttribute("data-mark", "original"));
  const canvas = await page.locator(".renderer-canvas").boundingBox();
  const selection = selectionPanel(page);

  await ridge(page).click();
  await expect(selectionHeading(page)).toBeFocused();
  await expect(backLink(page)).toHaveText("Map");
  await page.keyboard.press("Escape");
  await expect(selection).toHaveCount(0);
  await expect(ridge(page)).toBeFocused();

  await page.keyboard.press("Enter");
  await expect(selection).toBeVisible();
  await page.goBack();
  await expect(selection).toHaveCount(0);
  await page.goForward();
  await expect(selection).toBeVisible();
  // The same element stays when the window changes its shape.
  await selection.evaluate((item) => item.setAttribute("data-mark", "same"));
  for (const width of [768, 390, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(selection).toHaveAttribute("data-mark", "same");
  }
  await backLink(page).click();
  await expect(ridge(page)).toBeFocused();

  await openPlace(page, "Messages");
  await openPlace(page, "Ask");
  await openPlace(page, "Map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-mark",
    "original",
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  expect((await page.locator(".renderer-canvas").boundingBox())?.x).toBe(
    canvas?.x,
  );
});

test("keeps unsent text while the person visits other places", async ({
  page,
}) => {
  await openMap(page);
  await openMapOptions(page);
  const search = page.getByLabel("Radio", { exact: true });
  await search.fill("Unsent filter");
  await openPlace(page, "Ask");
  const question = page.getByRole("textbox", {
    name: "Or ask your own question",
  });
  await question.fill("An unsent question");
  await openSettings(page, "Appearance");
  await openPlace(page, "Ask");
  await expect(question).toHaveValue("An unsent question");
  await openPlace(page, "Map");
  await openMapOptions(page);
  await expect(search).toHaveValue("Unsent filter");
});

test("persists URL context across places, Back and Forward, deep links, and stream refreshes", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openMap(page);

  await openMapOptions(page);
  await page
    .getByLabel("Kind of radio", { exact: true })
    .selectOption("meshcore");
  await page.getByLabel("Radio", { exact: true }).fill("Repeater");
  const filteredResponse = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/workspace",
  );
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  expect((await filteredResponse).status()).toBe(200);
  const address = () => new URL(page.url());
  const expectFiltered = async (path: string): Promise<void> => {
    await expect.poll(() => address().pathname).toBe(path);
    expect(address().searchParams.get("protocol")).toBe("meshcore");
    expect(address().searchParams.get("search")).toBe("Repeater");
  };
  await expectFiltered("/map");

  await radioRow(page, /Fixture Repeater/).click();
  await expect.poll(() => address().searchParams.get("selected")).toBeTruthy();
  const selected = address().searchParams.get("selected");
  expect(address().searchParams.get("selected_kind")).toBe("node");
  await openView(page, "Topology");
  await expectFiltered("/topology");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-renderer",
    "topology",
  );
  await openSettings(page, "Connections");
  expect(address().pathname).toBe("/sources");
  expect(address().search).toBe("");
  await openPlace(page, "Map");
  await expectFiltered("/map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-renderer",
    "map",
  );

  // Back walks through the same pages, up to the radio that was open.
  for (let step = 0; step < 12; step += 1) {
    if (address().searchParams.get("selected") === selected) break;
    await page.goBack();
  }
  await expectFiltered("/map");
  expect(address().searchParams.get("selected")).toBe(selected);
  await expect(selectionPanel(page)).toContainText("Fixture Repeater");

  await backLink(page).click();
  await openMapOptions(page);
  const search = page.getByLabel("Radio", { exact: true });
  await search.fill("UnsavedDraft");
  const streamRefresh = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/workspace",
  );
  await refreshObservations(page);
  expect((await streamRefresh).status()).toBe(200);
  await expect(search).toHaveValue("UnsavedDraft");
  expect(address().searchParams.get("protocol")).toBe("meshcore");

  await page.goto(
    "/topology?token=ht_api_secret&password=pw&decode=plain&protocol=invalid&search=Ridge&selected_kind=node&selected=fixture-ridge",
  );
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-renderer",
    "topology",
  );
  const sanitized = new URL(page.url()).searchParams;
  expect(sanitized.has("token")).toBe(false);
  expect(sanitized.has("password")).toBe(false);
  expect(sanitized.has("decode")).toBe(false);
  expect(sanitized.has("protocol")).toBe(false);
  expect(sanitized.get("search")).toBe("Ridge");
  expect(sanitized.get("selected_kind")).toBe("node");
  expect(sanitized.get("selected")).toBe("fixture-ridge");
  await expect(selectionPanel(page)).toContainText("Fixture Ridge");
});

test("keeps Access mounted behind inert background on expiry to preserve one-time token and clears owner on sign out", async ({
  browser,
}) => {
  const context = await browser.newContext({
    baseURL: metadata.origin,
    reducedMotion: "reduce",
  });
  const page = await context.newPage();
  try {
    await page.addInitScript(() => {
      Object.defineProperty(window, "SharedWorker", {
        value: undefined,
        configurable: true,
      });
    });
    await page.route("**/api/v1/events*", async (route) => {
      await route.abort("failed");
    });

    await page.goto("/settings/access");
    await page.getByLabel("Username", { exact: true }).fill(metadata.username);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(
      page.getByRole("heading", {
        name: "Sharing and access",
        exact: true,
      }),
    ).toBeVisible();

    await page.getByRole("link", { name: "New API key", exact: true }).click();
    await page.getByLabel("Name of the key").fill("expiry retention token");
    await page
      .getByRole("button", { name: "Generate API key", exact: true })
      .click();
    const tokenField = page.locator("#issued-token");
    await expect(tokenField).toBeVisible();
    const tokenValue = await tokenField.inputValue();
    expect(tokenValue.startsWith("ht_api_")).toBe(true);

    await page.route(
      "**/api/v1/auth/me",
      async (route) => {
        await route.fulfill({
          status: 401,
          contentType: "application/problem+json",
          json: {
            status: 401,
            code: "authentication_required",
            detail: "Sign in again.",
            request_id: "f13-expiry",
            errors: [],
          },
        });
      },
      { times: 1 },
    );
    await page.route(
      "**/api/v1/auth/login",
      async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          json: {
            username: metadata.username,
            permissions: ["observe:read", "admin"],
            session_id: "synthetic-reauth-session",
          },
        });
      },
      { times: 1 },
    );

    const dialog = await refreshExpiredSession(page);
    await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
      "inert",
      "",
    );
    await expect(
      page.getByText("Only an administrator can see this page."),
    ).toHaveCount(0);
    await expect(tokenField).toHaveValue(tokenValue);

    await dialog.getByLabel("Password", { exact: true }).fill(password);
    await dialog.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
      "inert",
      "",
    );
    await expect(tokenField).toBeVisible();
    await expect(tokenField).toHaveValue(tokenValue);

    // BunnyUI cannot show this key again.
    await leaveWithDraft(page);
    await openSettings(page, "Account");
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(
      page.getByRole("heading", { name: "Sign in to BunnyUI" }),
    ).toBeVisible();
    await expect(tokenField).toHaveCount(0);
  } finally {
    await context.close();
  }
});

test("reopens required expired-session dialog on Escape or close and completes reauth without looping", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  await page.route("**/api/v1/events*", async (route) => {
    await route.abort("failed");
  });

  await openMap(page);

  await page.route(
    "**/api/v1/workspace*",
    async (route) => {
      await route.fulfill({
        status: 401,
        contentType: "application/problem+json",
        json: {
          status: 401,
          code: "authentication_required",
          detail: "Sign in to continue.",
          request_id: "f15-expiry",
          errors: [],
        },
      });
    },
    { times: 1 },
  );
  await page.route(
    "**/api/v1/auth/login",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        json: {
          username: metadata.username,
          permissions: ["observe:read", "admin"],
          session_id: "synthetic-reauth-session",
        },
      });
    },
    { times: 1 },
  );

  await openMapOptions(page);
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();

  const dialog = page.locator("dialog.session-dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Password", { exact: true })).toBeFocused();
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "inert",
    "",
  );

  for (let attempt = 0; attempt < 3; attempt += 1) {
    await page.keyboard.press("Escape");
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute("open", "");
  }

  await page.evaluate(() => {
    document.querySelector<HTMLDialogElement>("dialog.session-dialog")?.close();
  });
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute("open", "");

  await dialog.getByLabel("Password", { exact: true }).fill(password);
  await dialog.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
    "inert",
    "",
  );
  await expect(page.getByTestId("renderer-surface")).toBeVisible();

  const postReauthWorkspace = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/workspace",
  );
  await openMapOptions(page);
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  expect((await postReauthWorkspace).status()).toBe(200);
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
    "inert",
    "",
  );
});

test("isolates render errors per core feature, LazyFeature, and inspector slot with a safe way to try again", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });

  let breakPlugins = true;
  await page.route("**/api/v1/plugins", async (route) => {
    if (!breakPlugins) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            id: "malformed-plugin",
            version: "0.0.0",
            contract_version: 1,
            capabilities: null,
            required_permissions: [],
            lifecycle: [],
            configuration_schema: {},
          },
        ],
      }),
    });
  });

  await page.goto("/settings/plugins");
  const pluginBoundary = page.locator(
    '[data-feature-boundary="core.settings.plugins"]',
  );
  await expect(pluginBoundary).toBeVisible();
  await expect(pluginBoundary).toContainText("Plugins could not be shown");
  await expect(backLink(page)).toBeVisible();

  breakPlugins = false;
  await pluginBoundary
    .getByRole("button", { name: "Try again", exact: true })
    .click();
  await expect(page.getByRole("list", { name: "Plugins" })).toContainText(
    "bunnyui.fixture",
  );

  let breakSourcesRender = true;
  await page.route("**/api/v1/mqtt/sources", async (route) => {
    if (!breakSourcesRender) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([
        {
          id: "malformed-mqtt",
          revision: 1,
          client_id: "broken",
          credentials_set: false,
          settings: null,
        },
      ]),
    });
  });

  await page.goto("/sources/settings/malformed-mqtt");
  const sourcesBoundary = page.locator(
    '[data-feature-boundary="core.sources"]',
  );
  await expect(sourcesBoundary).toBeVisible();
  await expect(sourcesBoundary).toContainText("Connection could not be shown");
  await expect(backLink(page)).toBeVisible();

  breakSourcesRender = false;
  await sourcesBoundary
    .getByRole("button", { name: "Try again", exact: true })
    .click();
  await expect(
    page.getByText("This connection does not exist.", { exact: true }),
  ).toBeVisible();

  let breakInspectorNode = true;
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    if (!breakInspectorNode) {
      await route.fulfill({ response, json: payload });
      return;
    }
    const mutated = {
      ...payload,
      nodes: payload.nodes.map((item) =>
        item.id === "fixture-ridge"
          ? {
              ...item,
              position_history: [
                null,
              ] as unknown as Workspace["nodes"][number]["position_history"],
            }
          : item,
      ),
    };
    await route.fulfill({ response, json: mutated });
  });

  // Loading the map again makes sure that it has the data from above.
  await page.goto("/map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  await radioRow(page, /Fixture Ridge/).click();
  await expect(selectionHeading(page)).toHaveText("Fixture Ridge");
  await openRadioPage(page, "Place on the map");
  // What this section shows cannot be drawn, so it goes away as soon as it opens.
  await selectionPanel(page).locator("details.advanced > summary").click();

  const placeBoundary = page.locator(
    '[data-feature-boundary="core.workspace.radio"]',
  );
  await expect(placeBoundary).toContainText(
    "Place on the map could not be shown",
  );
  await expect(page.getByTestId("renderer-surface")).toBeVisible();
  // The page of the radio itself still works.
  await backLink(page).click();
  await expect(selectionHeading(page)).toHaveText("Fixture Ridge");
  await expect(
    selectionPanel(page).getByRole("button", {
      name: /^(Watch|Stop watching)$/,
    }),
  ).toBeVisible();
  await openRadioPage(page, "Place on the map");
  await selectionPanel(page).locator("details.advanced > summary").click();
  await expect(placeBoundary).toContainText("could not be shown");

  breakInspectorNode = false;
  await placeBoundary
    .getByRole("button", { name: "Try again", exact: true })
    .click();
  await expect(selectionHeading(page)).toHaveText("Place on the map");
  await expect(
    selectionPanel(page).getByLabel("Latitude", { exact: true }),
  ).toBeVisible();
});

test("keeps a page and its one-time token while the window changes", async ({
  page,
}) => {
  await page.goto("/settings/access");
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await page.getByLabel("Name of the key").fill("resize retention");
  await page
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  const token = page.locator("#issued-token");
  await expect(token).toBeVisible();
  const issued = await token.inputValue();
  for (const width of [390, 768, 320, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(token).toBeVisible();
    await expect(token).toHaveValue(issued);
  }
});

test("forgets observations with their permission, and asks for it again on request", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const permissions = ["observe:read"];
  await withPermissions(page, permissions);
  let reads = 0;
  await page.route("**/api/v1/workspace*", (route) => {
    reads += 1;
    return permissions.length
      ? route.fallback()
      : route.fulfill({
          status: 403,
          contentType: "application/problem+json",
          json: {
            status: 403,
            code: "permission_denied",
            detail: "Your account or key is not allowed to do that.",
            request_id: "fictional-observation-denial",
            errors: [],
          },
        });
  });
  await openMap(page);
  await ridge(page).click();
  await expect(selectionPanel(page)).toBeVisible();

  permissions.pop();
  await refreshObservations(page);
  const main = page.locator("#main");
  await expect(main).toContainText(
    "This page needs an account that can see radios and the map.",
  );
  await expect(main).not.toContainText("Fixture Ridge");
  await expect(page.getByTestId("renderer-surface")).toHaveCount(0);
  const denied = reads;
  await openPlace(page, "Settings");
  await openPlace(page, "Map");
  expect(reads).toBe(denied);

  permissions.push("observe:read");
  await page
    .getByRole("button", { name: "Check access again", exact: true })
    .click();
  // The address still holds the radio that was open.
  await expect(selectionPanel(page)).toContainText("Fixture Ridge");
  await expect(page.getByTestId("renderer-surface")).toBeVisible();
});

test("keeps the notice while a new attempt for live updates runs", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  await openMap(page);
  const notice = page.locator(".connection-notice");
  const stopped = "Live updates stopped BunnyUI tries again.";
  await expect(notice).toContainText(stopped);
  // Hold the next attempt in the middle.
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/snapshot", async (route) => {
    await held;
    await route.fallback();
  });
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-stream-state",
    "connecting",
    // The pause before an attempt grows to half a minute.
    { timeout: 40_000 },
  );
  await expect(notice).toContainText(stopped);
  await expect(
    notice.getByRole("button", { name: "Refresh now" }),
  ).toBeVisible();
  release();
});
