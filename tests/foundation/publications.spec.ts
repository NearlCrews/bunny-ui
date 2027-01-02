import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type {
  AccessKey,
  DirectSource,
  Identity,
  Network,
  Publication,
  VirtualNode,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { expectReflow, tabTo, withPermissions } from "./page-checks";
import {
  at,
  node,
  PublicationMock,
  published,
  valid,
} from "./publications-mock";
import { leaving, pressCenter, serveOne } from "./radio-mesh";
import { openDetails } from "./workspace-controls";

const evidence = resolve(".cache/bunny-ui/reviews/m5c-ui");
mkdirSync(evidence, { recursive: true, mode: 0o700 });
let authenticated: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.beforeAll(async ({ request }) => {
  authenticated = await signInFixture(request);
});
test.beforeEach(async ({ context, page }) => {
  await context.addCookies(authenticated.cookies);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== fixtureMetadata.origin && url.protocol !== "blob:")
      await route.abort();
    else await route.continue();
  });
});
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const TOKEN = "tskey-api-kFictional1CNTRL-fictional";

const HOME = "/settings/phone";
const CONNECTION = `${HOME}/${node.id}`;
/** The page of the names of one connection. */
const NAMES = `${CONNECTION}/name`;
const section = (page: Page) => page.locator("#main .page-parts");
const shown = (page: Page, label: string) =>
  page.locator(".published-name").filter({
    has: page.getByRole("heading", { name: label }),
  });
const tokenPart = (page: Page) =>
  page.getByRole("region", { name: "Tailscale token" });
/** The row on the main page that opens the page of the token. */
const tokenRow = (page: Page) =>
  section(page).getByRole("link", { name: /^Tailscale token/ });

async function openToken(page: Page): Promise<Locator> {
  await openDetails(page.locator("#main details.advanced"));
  await tokenRow(page).click();
  await expect(page).toHaveURL(/\/settings\/phone\/token$/);
  await expect(page.locator("#page-heading")).toHaveText("Tailscale token");
  return tokenPart(page);
}

async function open(page: Page, mock: PublicationMock): Promise<void> {
  await mock.install(page);
  await page.goto(NAMES);
  await expect(page.locator("#page-heading")).toHaveText("Tailscale name");
  await expect(section(page)).toContainText(node.settings.name);
}

async function accessible(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page })
    .include("#main")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
    .analyze();
  expect(results.violations.map((item) => item.id)).toEqual([]);
}

async function noSidewaysScroll(page: Page): Promise<void> {
  await expectReflow(page);
}

const capture = (target: Locator, name: string) =>
  target.screenshot({ path: resolve(evidence, `${name}.png`) });

test("stores and deletes a token through the real service, and never shows it again", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8);
  const headers = () => ({
    Origin: fixtureMetadata.origin,
    "Idempotency-Key": randomUUID(),
  });
  await signInFixture(request);
  const network = (await (
    await request.post("/api/v1/networks", {
      headers: headers(),
      data: { name: `Token network ${suffix}` },
    })
  ).json()) as Network;
  const source = await request.post("/api/v1/direct/sources", {
    headers: headers(),
    data: {
      name: `Token radio ${suffix}`,
      network_id: network.id,
      expected_node_id: `!${suffix}`,
      transport: "tcp",
      endpoint: "127.0.0.1",
      port: 9,
      enabled: false,
    },
  });
  expect(source.status()).toBe(202);
  const sources = (await (
    await request.get("/api/v1/direct/sources")
  ).json()) as DirectSource[];
  const created = await request.post("/api/v1/virtual-nodes", {
    headers: headers(),
    data: {
      name: `Token endpoint ${suffix}`,
      source_id: sources.find(
        (item) => item.settings.name === `Token radio ${suffix}`,
      )?.id,
      port: 4490,
    },
  });
  expect(created.status()).toBe(201);
  const endpoint = (await created.json()) as VirtualNode;

  await page.goto(HOME);
  await expect(
    page.getByRole("list", { name: "Phone connections" }),
  ).toBeVisible();
  const part = await openToken(page);
  await expect(part).toContainText("None");
  await part.getByLabel("API access token").fill(TOKEN);
  await part.getByRole("button", { name: "Save token" }).click();
  await expect(part).toContainText("Saved, not checked yet");
  await expect(part.getByLabel("API access token")).toHaveValue("");
  const answer = await request.get("/api/v1/integrations/tailscale");
  expect(await answer.text()).not.toContain("fictional");
  await part.getByRole("button", { name: "Delete token" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Existing names keep working");
  await dialog.getByRole("button", { name: "Delete token" }).click();
  await expect(part).toContainText("None");
  const removed = await request.delete(
    `/api/v1/virtual-nodes/${endpoint.id}?revision=${endpoint.revision}`,
    { headers: headers() },
  );
  expect(removed.status()).toBe(204);
});

test("adds a first name after it says who can connect", async ({ page }) => {
  const mock = new PublicationMock();
  await open(page, mock);
  await section(page).getByRole("link", { name: "Add Tailscale name" }).click();
  await expect(page).toHaveURL(new RegExp(`${NAMES}/new$`));
  await expect(page.locator("#page-heading")).toBeFocused();
  const field = section(page).getByLabel("Tailscale device name", {
    exact: true,
  });
  await expect(section(page)).toContainText("No password protects it");
  await expect(section(page)).toContainText("cannot read those rules");
  await expect(field).toHaveAccessibleDescription(
    "For example, roof. Tailscale adds the MagicDNS domain.",
  );
  await field.fill("ht-ridge.fictional.ts.net");
  await section(page).getByRole("button", { name: "Add name" }).click();
  await expect(field).toBeFocused();
  await expect(field).toHaveAttribute("aria-invalid", "true");
  expect(mock.requests).toEqual([]);
  await accessible(page);
  await capture(section(page), "add-name-1440");
  await field.fill("HT-Ridge");
  await section(page).getByRole("button", { name: "Add name" }).click();
  await expect(page).toHaveURL(new RegExp(`${NAMES}$`));
  await expect(section(page)).toContainText("ht-ridge saved.");
  await expect(shown(page, "ht-ridge")).toContainText("Starting");
  await expect(shown(page, "ht-ridge")).not.toContainText("ts.net");
  expect(mock.requests).toEqual([
    {
      method: "POST",
      url: "/publications",
      body: {
        virtual_node_id: node.id,
        label: "ht-ridge",
        replaces_id: null,
      },
    },
  ]);
  mock.names = [published({ last_app_at: null })];
  await expect(shown(page, "ht-ridge")).toContainText(
    "ht-ridge.fictional.ts.net",
    { timeout: 9_000 },
  );
  await expect(shown(page, "ht-ridge")).toContainText("No app has used it yet");
});

test("lets one connection use the name of the web page after it says for whom", async ({
  page,
}) => {
  const account = "owner@example.com";
  await page.route("**/api/v1/web-name", (route) =>
    route.fulfill({
      json: {
        step: "ready",
        title: "BunnyUI is ready for your other devices",
        revision: 3,
        label: "bunnyui",
        paragraphs: [],
        web_account: account,
      },
    }),
  );
  const mock = new PublicationMock([], {
    stored: false,
    revision: 0,
    state: "missing",
  });
  await open(page, mock);
  const use = section(page).getByRole("button", { name: "Use bunnyui" });
  await use.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Use bunnyui for Fictional gateway?");
  await expect(dialog).toContainText(
    "Devices of owner@example.com can connect to port 4403 without a password. They can read the messages of Fictional gateway, send as it, and receive the channel passwords.",
  );
  await accessible(page);
  await capture(dialog, "use-web-name-dialog");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  expect(mock.requests).toEqual([]);
  await use.click();
  await dialog.getByRole("button", { name: "Use name" }).click();
  await expect
    .poll(() => mock.requests)
    .toEqual([
      {
        method: "POST",
        url: "/publications",
        body: { virtual_node_id: node.id, web_account: account },
      },
    ]);

  mock.names = [
    published({ label: "bunnyui", device_id: null, web_account: account }),
  ];
  await page.reload();
  const name = shown(page, "bunnyui");
  await expect(name).toContainText("bunnyui.fictional.ts.net");
  await expect(use).toHaveCount(0);
  await expect(name.getByRole("link", { name: "Change name" })).toHaveAttribute(
    "href",
    "/settings/devices",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await accessible(page);
  await noSidewaysScroll(page);
  await capture(name, "web-name-390");
  await name.getByRole("button", { name: "Delete name" }).click();
  // The device belongs to the page, so nothing at Tailscale goes.
  await expect(dialog).toContainText("can no longer connect");
  await expect(dialog).not.toContainText("device");
});

test("changes a name in steps, and warns before it deletes the only proven name", async ({
  page,
}) => {
  const mock = new PublicationMock([published()]);
  await open(page, mock);
  await shown(page, "ht-ridge")
    .getByRole("link", { name: "Change name" })
    .click();
  await expect(section(page)).toContainText("ht-ridge keeps working");
  await expect(section(page)).toContainText("1 app connected now");
  await section(page)
    .getByLabel("New Tailscale device name", { exact: true })
    .fill("ht-cove");
  await section(page).getByRole("button", { name: "Add name" }).click();
  await expect(page).toHaveURL(new RegExp(`${NAMES}$`));
  await expect(shown(page, "ht-cove")).toContainText("New name");
  await expect(shown(page, "ht-ridge")).toContainText("Old name");
  await expect(section(page)).toContainText(
    "Wait until the new name is published",
  );
  expect(mock.requests[0]?.body).toMatchObject({ replaces_id: "first" });
  await accessible(page);
  await capture(section(page), "name-change-1440");

  await shown(page, "ht-ridge")
    .getByRole("button", { name: "Delete old name" })
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(
    "No app has connected through ht-cove yet",
  );
  await expect(dialog).toContainText("up to 60 seconds");
  await capture(dialog, "delete-unproven-1440");
  await dialog.getByRole("button", { name: "Cancel" }).click();

  mock.names = mock.names.map((item) =>
    item.id === "second"
      ? published({ ...item, ...{ state: "published", last_app_at: at } })
      : item,
  );
  await expect(shown(page, "ht-cove")).toContainText("Published", {
    timeout: 9_000,
  });
  await shown(page, "ht-ridge")
    .getByRole("button", { name: "Delete old name" })
    .click();
  await expect(dialog).not.toContainText("No app has connected");
  await dialog.getByRole("button", { name: "Delete name" }).click();
  await expect(shown(page, "ht-ridge")).toContainText("Deleting");
  await expect(shown(page, "ht-ridge").getByRole("button")).toHaveCount(0);
  expect(mock.requests.at(-1)).toMatchObject({
    method: "DELETE",
    url: "/publications/first?revision=1&accept_unproven=false",
  });
});

test("undoes a name change by deleting only the new name", async ({ page }) => {
  const mock = new PublicationMock([
    published(),
    published({ id: "second", label: "ht-cove", replaces_id: "first" }),
  ]);
  await open(page, mock);
  await shown(page, "ht-cove")
    .getByRole("button", { name: "Undo name change" })
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("ht-ridge stays as it is");
  await dialog.getByRole("button", { name: "Undo name change" }).click();
  await expect(shown(page, "ht-cove")).toContainText("Deleting");
  await expect(shown(page, "ht-ridge")).toContainText("Published");
  expect(mock.requests.at(-1)?.url).toMatch(/^\/publications\/second\?/);
});

test("names every address that opens again with the connection", async ({
  page,
}) => {
  const mock = new PublicationMock(
    [
      published(),
      published({
        id: "second",
        label: "bunnyui",
        device_id: null,
        web_account: "owner@example.com",
      }),
    ],
    valid,
    [
      {
        ...node,
        settings: { ...node.settings, enabled: false, can_send: false },
        status: { state: "off" },
      },
    ],
  );
  await mock.install(page);
  await page.goto(CONNECTION);
  await page
    .locator(".virtual-node")
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  const places = page.getByRole("dialog").getByRole("listitem");
  await expect(places.filter({ hasText: "ht-ridge" })).toHaveText(
    "Devices that your Tailscale rules allow, through port 4403 of ht-ridge",
  );
  await expect(places.filter({ hasText: "4403 of bunnyui" })).toHaveText(
    "Only devices of the Tailscale account owner@example.com, through port 4403 of bunnyui",
  );
});

test("turns a name off and on, and keeps an error of the service visible", async ({
  page,
}) => {
  const mock = new PublicationMock([published()]);
  await open(page, mock);
  const name = shown(page, "ht-ridge");
  await name.getByRole("button", { name: "Turn off name" }).click();
  await expect(name).toHaveAttribute("data-publication-state", "off");
  mock.refuse = {
    status: 409,
    code: "revision_conflict",
    detail: "Someone else changed this. Reload it before saving.",
  };
  await name.getByRole("button", { name: "Turn on name" }).click();
  await expect(
    section(page)
      .getByRole("alert")
      .filter({ hasText: "Someone else changed" }),
  ).toBeVisible();
  mock.refuse = null;
  await name.getByRole("button", { name: "Turn on name" }).click();
  await expect(name).toHaveAttribute("data-publication-state", "published");
  expect(mock.requests.map((item) => item.body)).toEqual([
    { revision: 1, wanted: false, accept_binding: false },
    { revision: 2, wanted: true, accept_binding: false },
    { revision: 2, wanted: true, accept_binding: false },
  ]);
});

const problems: [string, Partial<Publication>, RegExp, string | null][] = [
  [
    "name-conflict",
    {
      state: "name_conflict",
      status: {
        tailnet: "connected",
        full_name: "ht-ridge-1.fictional.ts.net",
        port_open: false,
      },
    },
    /another device already has ht-ridge/,
    null,
  ],
  [
    "removed",
    { state: "removed", status: { tailnet: "removed" } },
    /removed this device in Tailscale/,
    "Try again",
  ],
  [
    "waiting-for-key",
    {
      state: "waiting_for_key",
      status: { tailnet: "waiting_for_key", code: "access_key_expired" },
    },
    /stored Tailscale token has expired/,
    null,
  ],
  [
    "binding-changed",
    {
      state: "binding_changed",
      binding_changed: true,
      status: {
        tailnet: "off",
        full_name: "ht-ridge.fictional.ts.net",
        port_open: false,
      },
    },
    /leads to another radio/,
    "Review radio",
  ],
  [
    "publisher-absent",
    { state: "unavailable", status: { tailnet: "unavailable" } },
    /Start the BunnyUI publisher on the Docker host/,
    null,
  ],
];
for (const [name, changes, text, action] of problems)
  test(`says what is wrong and what to do: ${name}`, async ({ page }) => {
    const mock = new PublicationMock([published(changes)]);
    await open(page, mock);
    const item = shown(page, "ht-ridge");
    await expect(item).toContainText(text);
    await expect(item).not.toContainText("Published");
    await accessible(page);
    await page.setViewportSize({ width: 320, height: 800 });
    await noSidewaysScroll(page);
    await capture(item, `${name}-320`);
    await expect(item.getByRole("button", { name: "Try again" })).toHaveCount(
      action === "Try again" ? 1 : 0,
    );
    if (!action) return;
    await item.getByRole("button", { name: action }).click();
    if (action === "Review radio") {
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText("Fictional gateway");
      expect(mock.requests).toEqual([]);
      await dialog.getByRole("button", { name: "Use name" }).click();
    }
    await expect(item).toContainText("Published");
    expect(mock.requests[0]?.body).toEqual({
      revision: 1,
      wanted: true,
      accept_binding: action === "Review radio",
    });
  });

test("warns before the token expires, and refuses text that is no token", async ({
  page,
}) => {
  const soon = new Date(Date.now() + 5.5 * 86_400_000).toISOString();
  const mock = new PublicationMock([published()], {
    ...valid,
    expires_at: soon,
  });
  await mock.install(page);
  // The main page says it too, outside its closed section.
  await page.goto(HOME);
  await expect(section(page).getByText(/expires in 6 days/)).toBeVisible();
  await section(page)
    .getByRole("link", { name: "Replace the Tailscale token" })
    .click();
  const part = tokenPart(page);
  await expect(part).toContainText("expires in 6 days");
  const field = part.getByLabel("API access token");
  await expect(field).toHaveAttribute("type", "password");
  await field.fill("tskey-auth-kFictional1CNTRL-fictional");
  await part.getByRole("button", { name: "Save token" }).click();
  await expect(field).toBeFocused();
  await expect(part).toContainText("starts with tskey-api-");
  expect(mock.requests).toEqual([]);
  await accessible(page);
  await capture(part, "token-1440");
  await field.fill(TOKEN);
  await part.getByRole("button", { name: "Save token" }).click();
  await expect(part).toContainText("Saved, not checked yet");
  await expect(field).toHaveValue("");
  await expect(part).not.toContainText("expires in");
});

test("keeps a stored token in reach without a phone app connection", async ({
  page,
}) => {
  const mock = new PublicationMock([], valid, []);
  await mock.install(page);
  await page.goto(HOME);
  await expect(
    page.getByRole("button", { name: "Turn on for my phone" }),
  ).toBeVisible();
  const part = await openToken(page);
  await part.getByRole("button", { name: "Delete token" }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete token" })
    .click();
  await expect(part).toContainText("None");
  mock.token = { stored: false, revision: 0, state: "missing" };
  await page.goto(HOME);
  await expect(
    page.getByRole("button", { name: "Turn on for my phone" }),
  ).toBeVisible();
  await openDetails(page.locator("#main details.advanced"));
  await expect(tokenRow(page)).toHaveCount(0);
});

test("works with the keyboard alone at 200% zoom, and copies the full name", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.setViewportSize({ width: 720, height: 500 });
  await open(page, new PublicationMock([published()]));
  const item = shown(page, "ht-ridge");
  await tabTo(item.getByRole("button", { name: /^Copy name/ }));
  await page.keyboard.press("Enter");
  await expect(item.getByRole("status")).toHaveText("Name copied.");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    "ht-ridge.fictional.ts.net",
  );
  const change = item.getByRole("link", { name: "Change name" });
  await tabTo(change);
  await page.keyboard.press("Enter");
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(page.locator("#page-heading")).toHaveText("New Tailscale name");
  await tabTo(
    section(page).getByLabel("New Tailscale device name", { exact: true }),
  );
  await noSidewaysScroll(page);
  await tabTo(section(page).getByRole("button", { name: "Cancel" }));
  await page.keyboard.press("Enter");
  await expect(change).toBeFocused();
  await tabTo(item.getByRole("button", { name: "Delete name" }));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(item.getByRole("button", { name: "Delete name" })).toBeFocused();
  await capture(section(page), "zoom-200");
});

test("asks before a press on the map discards a name that waits on another page", async ({
  page,
}) => {
  await serveOne(page);
  const mock = new PublicationMock();
  await open(page, mock);
  await section(page).getByRole("link", { name: "Add Tailscale name" }).click();
  await section(page).locator("input").first().fill("ht-harbor");
  await page.goBack();
  await expect(page.locator("#page-heading")).toHaveText("Tailscale name");
  await pressCenter(page);
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(leaving(page)).toBeHidden();
  await expect(page).not.toHaveURL(/selected=barn/);
});

test("shows a viewer the state without the name, the token, or any action", async ({
  page,
}) => {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: ["observe:read"] },
    });
  });
  // The last response to an administrator can still have a name during a permission change.
  const mock = new PublicationMock([published()]);
  await open(page, mock);
  const item = page.locator(".published-name");
  await expect(item).toContainText("Published");
  await expect(item).toContainText("An administrator can see the name");
  await expect(item).not.toContainText("ht-ridge");
  await expect(item.getByRole("button")).toHaveCount(0);
  await expect(item.getByRole("link")).toHaveCount(0);
  await expect(section(page)).not.toContainText("ht-ridge");
  // Neither the other pages nor a direct link show more.
  await page.goto(CONNECTION);
  const row = section(page).getByRole("link", { name: /^Tailscale name/ });
  await expect(row).toContainText("Published");
  await expect(section(page)).not.toContainText("ht-ridge");
  await page.goto(`${NAMES}/new`);
  await expect(section(page)).toContainText(
    "your account must be an administrator that can send radio commands",
  );
  await expect(section(page).getByRole("textbox")).toHaveCount(0);
  await page.goto(HOME);
  await expect(section(page)).toContainText("Fictional endpoint");
  await expect(tokenRow(page)).toHaveCount(0);
  await page.goto(`${HOME}/token`);
  await expect(section(page)).toContainText(
    "Only an administrator can see and change the Tailscale token",
  );
  await expect(section(page).getByLabel("API access token")).toHaveCount(0);
});

test("explains who can add a missing name to a viewer", async ({ page }) => {
  await withPermissions(page, ["observe:read"]);
  await open(page, new PublicationMock());
  await expect(section(page)).toContainText(
    "This connection has no Tailscale name. An administrator can add one.",
  );
  await expect(
    section(page).getByText("Add Tailscale name", { exact: true }),
  ).toHaveCount(0);
});

test("describes disabled name actions when message permission is missing", async ({
  page,
}) => {
  await withPermissions(page, [
    "observe:read",
    "admin",
    "radio:command",
    "messages:read",
  ]);
  const mock = new PublicationMock();
  await open(page, mock);
  const add = section(page).getByRole("button", { name: "Add Tailscale name" });
  await expect(add).toBeDisabled();
  await expect(add).toHaveAccessibleDescription(
    /Only an account that can read and send messages/,
  );

  mock.names = [published({ wanted: false, state: "off" })];
  await page.reload();
  for (const label of ["Turn on name", "Change name"]) {
    const action = section(page).getByRole("button", {
      name: label,
      exact: true,
    });
    await expect(action).toBeDisabled();
    await expect(action).toHaveAccessibleDescription(
      /Only an account that can read and send messages/,
    );
  }
  await expect(
    section(page).getByRole("button", { name: "Delete name", exact: true }),
  ).toBeEnabled();
});

test("repeats the same token save after a lost answer and a newer status read", async ({
  page,
}) => {
  const mock = new PublicationMock();
  await mock.install(page);
  const writes: { key?: string; body: unknown }[] = [];
  await page.route("**/api/v1/integrations/tailscale", async (route) => {
    const request = route.request();
    if (request.method() !== "PUT") return route.fallback();
    const key = request.headers()["idempotency-key"];
    const body = request.postDataJSON();
    writes.push({ key, body });
    if (writes.length === 1) {
      mock.token = { stored: true, revision: 2, state: "unchecked" };
      return route.abort("failed");
    }
    return route.fulfill({ json: mock.token });
  });
  await page.clock.install();
  await page.goto(`${HOME}/token`);
  const part = tokenPart(page);
  const field = part.getByLabel("API access token");
  const save = part.getByRole("button", { name: "Save token" });
  await field.fill(TOKEN);
  await save.click();
  await expect(part.getByRole("alert")).toContainText(
    "The service could not be reached.",
  );
  await expect(field).toHaveValue("");
  await page.clock.fastForward(6_000);
  await expect(part).toContainText("Saved, not checked yet");
  await field.fill(TOKEN);
  await save.click();
  await expect(part.getByRole("status")).toContainText("Token saved.");
  expect(writes).toHaveLength(2);
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[0]?.body).toMatchObject({ revision: 1 });
  expect(writes[1]).toEqual(writes[0]);
});

test("leads from a waiting name to the token, and keeps the typed name on the way", async ({
  page,
}) => {
  const none: AccessKey = { stored: false, revision: 0, state: "missing" };
  const mock = new PublicationMock([], none);
  await open(page, mock);
  await section(page).getByRole("link", { name: "Add Tailscale name" }).click();
  const field = section(page).getByLabel("Tailscale device name", {
    exact: true,
  });
  await field.fill("ht-ridge");
  const token = section(page).getByRole("link", { name: "Tailscale token" });
  await token.click();
  await expect(page).toHaveURL(/\/settings\/phone\/token$/);
  await page.goBack();
  await expect(token).toBeFocused();
  await expect(field).toHaveValue("ht-ridge");
  await section(page).getByRole("button", { name: "Add name" }).click();
  await expect(shown(page, "ht-ridge")).toContainText("Starting");
  mock.names = [
    published({
      id: "second",
      state: "waiting_for_key",
      last_app_at: null,
      status: { tailnet: "waiting_for_key", code: "access_key_missing" },
    }),
  ];
  await shown(page, "ht-ridge")
    .getByRole("link", { name: "Add a Tailscale token" })
    .click({ timeout: 9_000 });
  await expect(page.locator("#page-heading")).toHaveText("Tailscale token");
});
