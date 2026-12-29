import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import {
  type APIRequestContext,
  expect,
  type Page,
  type Route,
  test,
} from "@playwright/test";
import type {
  DirectSource,
  Identity,
  Network,
  VirtualNode,
  VirtualNodeStatus,
} from "../../contracts/foundation-client/types.gen";
import { SendingPause, turnOnSending } from "./commands-mock";
import {
  allowReauthentication,
  fixtureMetadata,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import { expectReflow, tabTo, withPermissions } from "./page-checks";
import { leaving, pressCenter, serveOne } from "./radio-mesh";
import {
  openDetails,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";

const evidence = resolve(".cache/bunny-ui/reviews/m5a-ui");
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

const at = "2026-12-24T12:00:00Z";
const radio: DirectSource = {
  id: "fictional-gateway",
  revision: 1,
  settings: {
    name: "Fictional gateway",
    network_id: "fictional-network",
    expected_node_id: "!1234abcd",
    transport: "tcp",
    endpoint: "gateway.example.invalid",
    enabled: true,
  },
};
const listening: VirtualNodeStatus = {
  state: "listening",
  addresses: ["127.0.0.1:4403", "192.0.2.10:4403"],
  radio_ready: true,
  snapshot_at: at,
  sessions: [
    { id: "one", address: "192.0.2.21", connected_at: at, ready: true },
    { id: "two", address: "192.0.2.22", connected_at: at, ready: false },
  ],
  refusals: [{ kind: "set_config", count: 2, last_at: at }],
};
const endpoint = (changes: Partial<VirtualNode> = {}): VirtualNode => ({
  id: "fictional-endpoint",
  revision: 3,
  administration_until: null,
  settings: {
    name: "Fictional endpoint",
    source_id: radio.id,
    port: 4403,
    target_node_id: null,
    enabled: true,
    lan: true,
    tailnet: false,
    max_sessions: 8,
    can_send: true,
  },
  status: listening,
  ...changes,
});

/** Answers like the service, so that each test controls the state that it shows. */
class VirtualNodeMock {
  readonly requests: { method: string; path: string; body: unknown }[] = [];
  readonly keys: string[] = [];
  refuse: { status: number; code: string; detail: string } | null = null;
  readonly radios: DirectSource[] = [radio];
  constructor(public nodes: VirtualNode[]) {}

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/direct/sources", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: this.radios })
        : route.abort(),
    );
    await page.route(/\/api\/v1\/virtual-nodes/, (route) => this.answer(route));
  }

  private async answer(route: Route): Promise<void> {
    const request = route.request();
    const method = request.method();
    const path = new URL(request.url()).pathname.split("/virtual-nodes")[1];
    if (method === "GET") return route.fulfill({ json: this.nodes });
    const body = request.postDataJSON() as Record<string, unknown> | null;
    this.requests.push({ method, path: path ?? "", body });
    this.keys.push(request.headers()["idempotency-key"] ?? "");
    if (this.refuse) {
      const { status, ...problem } = this.refuse;
      return route.fulfill({ status, json: { status, ...problem } });
    }
    if (method === "DELETE") {
      this.nodes = [];
      return route.fulfill({ status: 204 });
    }
    const found = this.nodes[0] ?? endpoint({ revision: 0 });
    const next = path?.endsWith("/administration")
      ? {
          ...found,
          administration_until: body?.allowed ? "2026-12-24T13:00:00Z" : null,
        }
      : {
          ...found,
          settings: { ...found.settings, ...body },
          status: body?.enabled ? listening : { state: "off" },
        };
    this.nodes = [{ ...next, revision: found.revision + 1 }];
    return route.fulfill({
      status: method === "POST" ? 201 : 200,
      json: this.nodes[0],
    });
  }
}

const HOME = "/settings/phone";
const CONNECTION = `${HOME}/fictional-endpoint`;
const section = (page: Page) => page.locator("#main .page-parts");
/** The connections on the main page. Each one opens its own page. */
const rows = (page: Page) =>
  page.getByRole("list", { name: "Phone connections" }).getByRole("link");
/** The page of one connection. */
const card = (page: Page) => page.locator(".virtual-node");
/** Exact values, connected apps, and rare actions. */
const details = (page: Page) => card(page).locator("details.advanced");
const editor = (page: Page) => page.locator(".virtual-node-editor");
const change = (page: Page) =>
  card(page).getByRole("link", { name: "Change settings", exact: true });
const heading = (page: Page) => page.locator("#page-heading");
const back = (page: Page, name: string) =>
  page.locator("#main").getByRole("link", { name, exact: true });

/** No section can hide another one. */
async function openAdvanced(page: Page): Promise<void> {
  await expect(card(page)).toBeVisible();
  await openDetails(details(page));
  await expect(page.locator("#main details")).toHaveCount(1);
}

async function accessible(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page })
    .include("#main, dialog[open]")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
    .analyze();
  expect(results.violations.map((item) => item.id)).toEqual([]);
}

async function capture(page: Page, name: string): Promise<void> {
  await section(page).screenshot({ path: resolve(evidence, `${name}.png`) });
}

async function noSidewaysScroll(page: Page): Promise<void> {
  await expectReflow(page);
}

test("creates, edits, and deletes a virtual node through the real service, which opens no port on synthetic data", async ({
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
      data: { name: `Endpoint network ${suffix}` },
    })
  ).json()) as Network;
  const name = `Endpoint radio ${suffix}`;
  const created = await request.post("/api/v1/direct/sources", {
    headers: headers(),
    data: {
      name,
      network_id: network.id,
      expected_node_id: `!${suffix}`,
      transport: "tcp",
      endpoint: "127.0.0.1",
      port: 9,
      enabled: false,
    },
  });
  expect(created.status()).toBe(202);

  await page.goto(HOME);
  // Another test can have left a connection. Then the form has its own page.
  await expect(editor(page).or(rows(page).first()).first()).toBeVisible();
  const others = await rows(page).count();
  if (others) {
    await page.getByRole("link", { name: "Add another connection" }).click();
    await expect(page).toHaveURL(/\/settings\/phone\/new$/);
  }
  await openDetails(editor(page).locator("details.advanced"));
  // The first free port, so that no connection takes the port of another one.
  const port = await editor(page)
    .getByLabel("Port", { exact: true })
    .inputValue();
  if (!others) expect(port).toBe("4403");
  const own = `Endpoint ${suffix}`;
  await editor(page).getByLabel("Name", { exact: true }).fill(own);
  await editor(page)
    .getByLabel("Radio", { exact: true })
    .selectOption({ label: name });
  await editor(page)
    .getByRole("button", { name: "Turn on for my phone" })
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(`Turn on ${own}?`);
  await expect(dialog).toContainText("without a password");
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  // The reason is beside the form, which keeps what was typed.
  await expect(dialog).toHaveCount(0);
  await expect(editor(page).getByRole("alert")).toContainText(
    "empty collection profile",
  );
  await expect(editor(page).getByLabel("Name", { exact: true })).toHaveValue(
    own,
  );
  await editor(page)
    .getByRole("button", { name: "Save, but keep it off" })
    .click();
  // The new connection has its own page.
  await expect(page).toHaveURL(/\/settings\/phone\/[^/]+$/);
  await expect(heading(page)).toHaveText(own);
  const item = card(page);
  const more = details(page);
  await expect(item).toHaveAttribute("data-virtual-node-state", "off");
  await openAdvanced(page);
  await expect(
    more.getByText(`${port}, closed`, { exact: true }),
  ).toBeVisible();

  await item.getByRole("button", { name: "Turn on" }).click();
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(dialog).toContainText("empty collection profile");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(item).toHaveAttribute("data-virtual-node-state", "off");

  await change(page).click();
  await openDetails(editor(page).locator("details.advanced"));
  await editor(page)
    .getByRole("checkbox", { name: /^Show only one radio/ })
    .check();
  await editor(page).getByLabel("Radio to show").fill(`!${suffix}`);
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(editor(page).getByRole("alert")).not.toBeEmpty();
  await editor(page).getByLabel("Radio to show").fill("!0a0b0c0d");
  await editor(page)
    .getByLabel(/^Let the app send/)
    .uncheck();
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(section(page)).toContainText(
    `Reaches only one other radio, !0a0b0c0d, through ${name}`,
  );
  await change(page).click();
  await expect(editor(page).getByLabel(/^Let the app send/)).not.toBeChecked();
  await editor(page).getByRole("button", { name: "Cancel" }).click();

  await openAdvanced(page);
  await more.getByRole("button", { name: /^Delete/ }).click();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL(/\/settings\/phone$/);
  await expect(item).toHaveCount(0);
  await expect(rows(page).filter({ hasText: own })).toHaveCount(0);
  await expect(section(page).getByRole("status").first()).toContainText(
    "deleted",
  );
});

test("sets up the app in one step, and then shows the address for the phone", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const mock = new VirtualNodeMock([]);
  await mock.install(page);
  await page.goto(HOME);
  await expect(
    page.getByRole("heading", { name: "Phone app", exact: true }),
  ).toBeVisible();
  await expect(editor(page).getByLabel("Radio", { exact: true })).toHaveValue(
    radio.id,
  );
  await expect(editor(page).getByLabel(/^Let the app send/)).toBeChecked();
  await accessible(page);
  await capture(page, "first-1440");
  const turnOn = editor(page).getByRole("button", {
    name: "Turn on for my phone",
  });
  await turnOn.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("can send as Fictional gateway");
  await expect(dialog).toContainText("Every device on your home network");
  await page.keyboard.press("Escape");
  await expect(turnOn).toBeFocused();
  // Nothing exists before a person confirmed who can connect.
  expect(mock.requests).toEqual([]);

  await editor(page)
    .getByLabel(/^Let the app send/)
    .uncheck();
  await turnOn.click();
  await expect(dialog).toContainText("It cannot send.");
  await expect(dialog).not.toContainText("can send as");
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`${CONNECTION}$`));
  await expect(card(page)).toContainText("192.0.2.10:4403");
  // Only what a person sees: the closed section also has the address of this computer.
  await expect(card(page)).not.toContainText("127.0.0.1", {
    useInnerText: true,
  });
  await expect(card(page)).toContainText("Apps can read, but not send.");
  await expect(page.locator("#page-heading")).toBeFocused();
  expect(mock.requests).toEqual([
    {
      method: "POST",
      path: "",
      body: {
        name: "Fictional gateway at home",
        source_id: radio.id,
        port: 4403,
        target_node_id: null,
        enabled: true,
        lan: true,
        tailnet: false,
        max_sessions: 8,
        can_send: false,
      },
    },
  ]);
  await card(page).getByRole("button", { name: /^Copy/ }).click();
  await expect(card(page).getByRole("status")).toHaveText("Address copied.");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    "192.0.2.10:4403",
  );
  // The main page then answers the same question for every connection.
  await back(page, "Phone app").click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText("2 apps connected");
  await expect(rows(page)).toContainText("192.0.2.10:4403");
  await expect(rows(page)).not.toContainText("127.0.0.1");
});

test("leads to a wrong value under Advanced, and to a first radio", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([]);
  await mock.install(page);
  await page.goto(HOME);
  const more = editor(page).locator("details.advanced");
  await openDetails(more);
  await editor(page).getByLabel("Port", { exact: true }).fill("80");
  await more.locator("summary").click();
  await editor(page)
    .getByRole("button", { name: "Turn on for my phone" })
    .click();
  await expect(editor(page).getByLabel("Port", { exact: true })).toBeFocused();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(mock.requests).toEqual([]);

  mock.radios.length = 0;
  await page.reload();
  await section(page).getByRole("link", { name: "Connect a radio" }).click();
  await expect(page).toHaveURL(/\/sources\/add$/);
});

test("shows connected apps, the radio, and refused requests, and keeps focus while it refreshes", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([endpoint()]);
  await mock.install(page);
  await page.goto(CONNECTION);
  await expect(card(page)).toContainText("2 apps connected");
  await openAdvanced(page);
  await expect(details(page)).toContainText("192.0.2.10:4403");
  await expect(details(page)).toContainText("192.0.2.21");
  await expect(details(page)).toContainText("Refused");
  await expect(
    details(page).getByRole("heading", { name: "Refused requests" }),
  ).toBeVisible();
  await expect(details(page).getByRole("table")).toContainText(
    "Radio settings",
  );
  await accessible(page);
  await capture(page, "connected-1440");
  const edit = change(page);
  await edit.focus();
  mock.nodes = [
    endpoint({ status: { ...listening, radio_ready: false, sessions: [] } }),
  ];
  await expect(card(page)).toContainText("Ready for apps", { timeout: 9_000 });
  await expect(card(page)).toContainText("Apps can read, but not send");
  await expect(edit).toBeFocused();
  await page.setViewportSize({ width: 320, height: 800 });
  await noSidewaysScroll(page);
  await capture(page, "radio-lost-320");
});

test("says when nothing can be sent, because transmissions are paused", async ({
  page,
}) => {
  await new VirtualNodeMock([endpoint()]).install(page);
  let paused = true;
  // The page then reads the snapshot itself, where a route can change it.
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", { value: undefined });
  });
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const snapshot = (await response.json()) as object;
    await route.fulfill({
      response,
      json: { ...snapshot, transmissions_paused: paused },
    });
  });
  const notice = section(page).getByText("All sending is paused");
  await page.goto(CONNECTION);
  await expect(card(page)).toContainText("2 apps connected");
  await expect(notice).toBeVisible();
  await page.goto(HOME);
  await expect(notice).toBeVisible();
  await expect(section(page)).toContainText("Apps can only read.");
  await capture(page, "paused-1440");
  const pause = new SendingPause();
  await pause.install(page);
  paused = false;
  await turnOnSending(page);
  await expect(rows(page)).toContainText("2 apps connected");
  await expect(notice).toHaveCount(0);
  await rows(page).click();
  await expect(card(page)).toContainText("2 apps connected");
  await expect(notice).toHaveCount(0);
});

test("says which networks open, and that no password protects them, before it turns on", async ({
  page,
}) => {
  const off = endpoint({ status: { state: "off" } });
  const mock = new VirtualNodeMock([
    { ...off, settings: { ...off.settings, enabled: false } },
  ]);
  await mock.install(page);
  await page.goto(CONNECTION);
  await card(page).getByRole("button", { name: "Turn on" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Every device on your home network");
  await expect(dialog).toContainText("receives the channel passwords");
  await expect(dialog).toContainText("without a password");
  expect(mock.requests).toEqual([]);
  await accessible(page);
  await dialog.screenshot({ path: resolve(evidence, "turn-on-1440.png") });
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(card(page)).toHaveAttribute(
    "data-virtual-node-state",
    "listening",
  );
  expect(mock.requests[0]?.body).toMatchObject({ enabled: true, revision: 3 });
  await card(page).getByRole("button", { name: "Turn off" }).click();
  await expect(card(page)).toHaveAttribute("data-virtual-node-state", "off");
  await expect(page.locator("#page-heading")).toBeFocused();
});

test("allows settings changes only after a warning, and ends them at once", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([endpoint()]);
  await mock.install(page);
  await page.goto(CONNECTION);
  await openAdvanced(page);
  await details(page)
    .getByRole("button", { name: "Allow settings changes for 1 hour" })
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("cut the radio off from the mesh");
  await expect(dialog).toContainText("Channel passwords are not hidden");
  await dialog.screenshot({ path: resolve(evidence, "allow-1440.png") });
  await dialog.getByRole("button", { name: "Allow for 1 hour" }).click();
  await expect(details(page)).toContainText(/Allowed until .*\d:00/);
  await card(page)
    .getByRole("button", { name: "Refuse settings changes now" })
    .click();
  await expect(
    details(page).getByRole("button", {
      name: /^Allow settings changes/,
    }),
  ).toBeVisible();
  expect(mock.requests.map((item) => item.body)).toEqual([
    { allowed: true, revision: 3 },
    { allowed: false, revision: 4 },
  ]);

  // An app that cannot send must not change the radio either.
  mock.nodes = mock.nodes.map((item) => ({
    ...item,
    settings: { ...item.settings, can_send: false },
  }));
  await page.reload();
  await openAdvanced(page);
  await expect(details(page)).toBeVisible();
  await expect(
    details(page).getByRole("button", {
      name: /^Allow settings changes/,
    }),
  ).toHaveCount(0);
});

test("keeps saying that turning off or refusing changes failed", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([
    endpoint({ administration_until: "2026-12-24T13:00:00Z" }),
  ]);
  mock.refuse = {
    status: 503,
    code: "storage_unavailable",
    detail: "Fictional storage outage.",
  };
  await mock.install(page);
  await page.goto(CONNECTION);
  await expect(card(page)).toBeVisible();
  for (const name of [/^Turn off/, "Refuse settings changes now"]) {
    const reads = page.waitForResponse(
      (response) =>
        response.url().endsWith("/virtual-nodes") &&
        response.request().method() === "GET" &&
        mock.requests.length > 0,
    );
    await section(page).getByRole("button", { name }).click();
    const alert = section(page)
      .getByRole("alert")
      .filter({ hasText: "Fictional storage outage" });
    await expect(alert).toBeVisible();
    // The list that is read after the failure must not hide it.
    await reads;
    await expect(alert).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
  }
  await expect(card(page)).toHaveAttribute(
    "data-virtual-node-state",
    "listening",
  );
  // The next action succeeds, and the old error is gone.
  mock.refuse = null;
  await change(page).click();
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(card(page)).toBeVisible();
  await expect(section(page).getByRole("status").first()).toContainText(
    "saved",
  );
  await expect(section(page).getByRole("alert")).toHaveCount(0);
});

test("works with the keyboard alone at 200% zoom", async ({ page }) => {
  await page.setViewportSize({ width: 720, height: 500 });
  const off = endpoint({ status: { state: "off" } });
  const mock = new VirtualNodeMock([
    { ...off, settings: { ...off.settings, enabled: false } },
  ]);
  await mock.install(page);
  await page.goto(HOME);
  await expect(rows(page)).toBeVisible();
  await noSidewaysScroll(page);
  await heading(page).focus();
  await tabTo(rows(page));
  await page.keyboard.press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(card(page)).toBeVisible();
  await noSidewaysScroll(page);
  await tabTo(card(page).getByRole("button", { name: "Turn on" }));
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(mock.requests).toEqual([]);
  await tabTo(card(page).getByRole("button", { name: "Turn on" }));
  await page.keyboard.press("Enter");
  await tabTo(dialog.getByRole("button", { name: "Turn on", exact: true }));
  await page.keyboard.press("Enter");
  await expect(card(page)).toHaveAttribute(
    "data-virtual-node-state",
    "listening",
  );
  await tabTo(details(page).locator("> summary"));
  await page.keyboard.press("Enter");
  await expect(details(page)).toHaveAttribute("open", "");
  await tabTo(change(page), "Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Change settings", exact: true }),
  ).toBeFocused();
  await noSidewaysScroll(page);
  const name = editor(page).getByLabel("Name", { exact: true });
  await tabTo(name);
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.type("Renamed endpoint");
  await tabTo(editor(page).getByRole("button", { name: "Save", exact: true }));
  await page.keyboard.press("Enter");
  await expect(heading(page)).toHaveText("Renamed endpoint");
  await expect(change(page)).toBeFocused();
  await capture(page, "zoom-200");
});

test("keeps the gateway and the remote node apart, and offers no settings changes for it", async ({
  page,
}) => {
  const routed = endpoint({ status: { ...listening, refusals: [] } });
  const mock = new VirtualNodeMock([
    {
      ...routed,
      settings: { ...routed.settings, target_node_id: "!0a0b0c0d" },
    },
  ]);
  await mock.install(page);
  await page.goto(CONNECTION);
  await expect(section(page)).toContainText(
    "Reaches only one other radio, !0a0b0c0d, through Fictional gateway",
  );
  await openAdvanced(page);
  await expect(details(page)).toContainText("Gateway radio");
  await expect(
    card(page).getByRole("button", { name: /settings changes/ }),
  ).toHaveCount(0);
  await capture(page, "remote-node-1440");
  await card(page).getByRole("button", { name: "Turn off" }).click();
  await card(page).getByRole("button", { name: "Turn on" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(
    "read direct messages between Fictional gateway and !0a0b0c0d",
  );
  await expect(dialog).not.toContainText("send in channels");
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(card(page)).toHaveAttribute(
    "data-virtual-node-state",
    "listening",
  );
  mock.requests.length = 0;
  await change(page).click();
  await openDetails(editor(page).locator("details.advanced"));
  await expect(
    editor(page).getByRole("checkbox", { name: /^Show only one radio/ }),
  ).toBeChecked();
  await expect(editor(page)).toContainText(
    "For talking to a single radio, such as one of yours on a far roof.",
  );
  await expect(editor(page)).toContainText(
    "Fictional gateway passes on everything that you send to it",
  );
  await editor(page).getByLabel("Radio to show").fill("ridge");
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(editor(page).getByLabel("Radio to show")).toBeFocused();
  expect(mock.requests).toEqual([]);
  await expect(editor(page)).toContainText("a change applies at once");
  await expect(editor(page)).toContainText("receives the channel passwords");
  await accessible(page);
  await capture(page, "editor-1440");
  await page.setViewportSize({ width: 320, height: 800 });
  await noSidewaysScroll(page);
  await capture(page, "editor-320");
});

test("explains a used port, and stops a save that would undo another change", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([
    endpoint({ status: { state: "failed", code: "port_in_use" } }),
  ]);
  await mock.install(page);
  await page.goto(HOME);
  await expect(rows(page)).toContainText("Cannot accept apps. Needs a look.");
  await rows(page).click();
  await expect(card(page)).toContainText("Cannot accept apps");
  await expect(card(page)).toContainText("Another program uses port 4403");
  await change(page).click();
  await openDetails(editor(page).locator("details.advanced"));
  await editor(page).getByLabel("Port", { exact: true }).fill("4404");
  mock.refuse = {
    status: 409,
    code: "revision_conflict",
    detail: "Someone else changed this. Reload it before saving.",
  };
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(editor(page).getByRole("alert")).toContainText("Reload");
  await expect(
    editor(page).getByRole("button", { name: "Save", exact: true }),
  ).toBeDisabled();
  await editor(page).getByRole("button", { name: "Close and reload" }).click();
  await expect(change(page)).toBeFocused();
});

test("says in plain words that an address of this computer is missing", async ({
  page,
}) => {
  const mock = new VirtualNodeMock([]);
  await mock.install(page);
  for (const [code, sentence] of [
    [
      "lan_address_not_configured",
      "Phones cannot connect yet, because BunnyUI does not know the address of this computer on your network. The deployment guide shows how to set it. A Tailscale name works without it.",
    ],
    [
      "tailnet_address_not_configured",
      "Phones cannot connect through Tailscale yet, because BunnyUI does not know the Tailscale address of this computer. The deployment guide shows how to set it.",
    ],
  ] as const)
    await test.step(code, async () => {
      const node = endpoint({
        status: {
          ...listening,
          code,
          addresses: ["127.0.0.1:4403"],
          sessions: [],
        },
      });
      const tailnet = code.startsWith("tailnet");
      mock.nodes = [
        { ...node, settings: { ...node.settings, lan: !tailnet, tailnet } },
      ];
      await page.goto(CONNECTION);
      await openAdvanced(page);
      await expect(
        card(page).getByText(sentence, { exact: true }),
      ).toBeVisible();
      // A person cannot use the name of a setting or of a service.
      const internal = /BUNNY_UI_|connectors/;
      await expect(page.locator("#main")).not.toContainText(internal);
      await page.goto(HOME);
      await expect(rows(page)).toContainText("Ready for apps. Needs a look.");
      await expect(page.locator("#main")).not.toContainText(internal);
    });
});

for (const { permissions, text, enable } of [
  { permissions: ["observe:read"], text: "2 apps connected", enable: null },
  {
    permissions: ["observe:read", "admin", "radio:command"],
    text: "Only an account that can read and send messages",
    enable: false,
  },
])
  test(`offers only what ${permissions.join(", ")} permits`, async ({
    page,
  }) => {
    await page.route("**/api/v1/auth/me", async (route) => {
      const response = await route.fetch();
      const identity = (await response.json()) as Identity;
      await route.fulfill({ response, json: { ...identity, permissions } });
    });
    const on = endpoint();
    const sessions = on.status?.sessions?.map((item) => ({
      ...item,
      address: null,
    }));
    const mock = new VirtualNodeMock([
      enable === null
        ? { ...on, status: { ...listening, addresses: [], sessions } }
        : {
            ...on,
            settings: { ...on.settings, enabled: false },
            status: { state: "off" },
          },
    ]);
    await mock.install(page);
    if (enable === null)
      await page.route("**/api/v1/direct/sources", (route) =>
        route.fulfill({
          status: 403,
          json: { code: "permission_denied", detail: "Not permitted." },
        }),
      );
    await page.goto(CONNECTION);
    await expect(section(page)).toContainText(text);
    if (enable === null) {
      // Nothing that this account can read has the name of the radio.
      await expect(
        section(page).getByText("Uses one of your radios", { exact: true }),
      ).toBeVisible();
      await expect(page.locator("#main")).not.toContainText(radio.id);
      await openAdvanced(page);
      await expect(card(page).getByRole("button")).toHaveCount(0);
      await expect(change(page)).toHaveCount(0);
      await expect(details(page).getByRole("button")).toHaveCount(0);
      await expect(details(page)).toContainText("App 1");
      await expect(card(page)).toContainText(
        "An administrator can see the address",
      );
      await page.goto(HOME);
      await expect(rows(page)).toContainText(text);
      await expect(rows(page)).toContainText("Port 4403");
      await expect(
        page.getByRole("link", { name: "Add another connection" }),
      ).toHaveCount(0);
      for (const path of [`${CONNECTION}/settings`, `${HOME}/new`]) {
        await page.goto(path);
        await expect(section(page)).toContainText(
          "An administrator who can send radio commands can set this up.",
        );
        await expect(editor(page)).toHaveCount(0);
      }
    } else
      await expect(
        card(page).getByRole("button", { name: "Turn on" }),
      ).toBeDisabled();
  });

test.describe("Virtual node recovery", () => {
  // Exercise recovery in its own session so unrelated catalog reads in the
  // earlier cases cannot exhaust this session's request allowance.
  test.beforeAll(async ({ request }) => {
    authenticated = await signInFixture(request);
  });

  for (const path of ["publications", "integrations/tailscale"]) {
    test(`keeps the port controls available when ${path} fails`, async ({
      page,
    }) => {
      const mock = new VirtualNodeMock([endpoint()]);
      await mock.install(page);
      await page.route(`**/api/v1/${path}`, (route) =>
        route.fulfill({
          status: 503,
          json: { code: "storage_unavailable", detail: "Fictional outage." },
        }),
      );
      await page.goto(CONNECTION);
      await expect(section(page).getByRole("alert").first()).toContainText(
        "Fictional outage.",
      );
      await card(page)
        .getByRole("button", { name: "Turn off", exact: true })
        .click();
      await expect(card(page)).toHaveAttribute(
        "data-virtual-node-state",
        "off",
      );
      expect(mock.requests[0]?.body).toMatchObject({ enabled: false });
    });
  }

  for (const status of [401, 503]) {
    test(`loads the direct radios after a ${status} while the page stays open`, async ({
      page,
    }) => {
      await allowReauthentication(page);
      await new VirtualNodeMock([]).install(page);
      let unavailable = true;
      await page.route("**/api/v1/direct/sources", (route) =>
        unavailable
          ? route.fulfill({
              status,
              json: {
                code: status === 401 ? "auth_required" : "storage_unavailable",
                detail: "Radio list unavailable.",
              },
            })
          : route.fallback(),
      );
      await page.goto(HOME);
      if (status === 401) {
        await expect(
          page.getByRole("dialog", { name: "Sign in to continue" }),
        ).toBeVisible();
        unavailable = false;
        await reauthenticate(page);
      } else {
        await expect(section(page)).toContainText("Radio list unavailable.");
        await expect(section(page)).not.toContainText("First connect a radio");
        unavailable = false;
      }
      await expect(page.locator("#virtual-node-radio")).toHaveValue(radio.id);
      await expect(section(page)).not.toContainText("Radio list unavailable.");
    });
  }

  test("keeps the virtual node draft and the same request key through a sign-in", async ({
    page,
  }) => {
    await allowReauthentication(page);
    const mock = new VirtualNodeMock([endpoint()]);
    await mock.install(page);
    await page.goto(CONNECTION);
    await change(page).click();
    const name = editor(page).getByLabel("Name", { exact: true });
    const save = editor(page).getByRole("button", {
      name: "Save",
      exact: true,
    });
    await name.fill("Renamed endpoint");
    mock.refuse = {
      status: 401,
      code: "auth_required",
      detail: "Sign in again.",
    };
    await save.click();
    await reauthenticate(page);
    await expect(name).toHaveValue("Renamed endpoint");
    mock.refuse = null;
    await save.click();
    await expect(card(page)).toBeVisible();
    await expect(heading(page)).toHaveText("Renamed endpoint");
    expect(mock.keys[0]).toBeTruthy();
    expect(mock.keys).toEqual([mock.keys[0], mock.keys[0]]);
    expect(mock.requests[1]).toEqual(mock.requests[0]);
  });

  test("removes open editors and private addresses when permissions change", async ({
    page,
  }) => {
    const permissions = [
      "observe:read",
      "admin",
      "radio:command",
      "messages:read",
      "messages:send",
    ];
    await stopLiveUpdates(page);
    await withPermissions(page, permissions);
    await new VirtualNodeMock([endpoint()]).install(page);
    await page.route("**/api/v1/integrations/tailscale", (route) =>
      route.fulfill({ json: { stored: false, revision: 0, state: "missing" } }),
    );
    const token = section(page).getByRole("link", { name: /^Tailscale token/ });
    await page.goto(HOME);
    await openDetails(section(page).locator("> details.advanced"));
    await expect(token).toBeVisible();
    await rows(page).click();
    await change(page).click();
    await expect(editor(page)).toBeVisible();
    permissions.pop();
    await refreshObservations(page);
    await expect(editor(page)).toHaveCount(0);
    await back(page, "Phone connection").click();
    await expect(
      card(page).getByRole("button", { name: "Change settings", exact: true }),
    ).toBeDisabled();
    await expect(
      card(page).getByRole("button", { name: "Turn off", exact: true }),
    ).toBeEnabled();
    await openAdvanced(page);
    await expect(details(page)).toContainText("192.0.2.10:4403");
    permissions.splice(1);
    await refreshObservations(page);
    await expect(details(page)).toContainText("App 1");
    await expect(section(page)).not.toContainText("192.0.2.");
    await expect(card(page).getByRole("button")).toHaveCount(0);
    await expect(change(page)).toHaveCount(0);

    // The page says what is missing, and can ask again.
    const denied = page.getByText("Administrator permission required", {
      exact: true,
    });
    await expect(denied).toBeVisible();
    await back(page, "Phone app").click();
    await expect(rows(page)).toContainText("2 apps connected");
    await expect(rows(page)).not.toContainText("192.0.2.");
    await expect(token).toHaveCount(0);
    await expect(denied).toBeVisible();
    await page.goBack();
    await expect(card(page)).toBeVisible();
    await expect(denied).toBeVisible();
    permissions.push("admin");
    await page
      .getByRole("button", { name: "Check access again", exact: true })
      .press("Enter");
    await expect(details(page)).toContainText("192.0.2.10:4403");
    await expect(denied).toHaveCount(0);
    await expect(heading(page)).toBeFocused();
  });
});

test.describe("The pages of the phone app", () => {
  test.beforeAll(async ({ request }) => {
    authenticated = await signInFixture(request);
  });
  const second = endpoint({ id: "second-endpoint", status: { state: "off" } });
  second.settings = { ...second.settings, name: "Otter Cove", enabled: false };

  test("go back to the row or link that opened them, by link, by browser, and by Escape", async ({
    page,
  }) => {
    await new VirtualNodeMock([endpoint(), second]).install(page);
    await page.goto(HOME);
    await expect(rows(page)).toHaveCount(2);
    const row = rows(page).filter({ hasText: "Otter Cove" });
    const name = section(page).getByRole("link", { name: /^Tailscale name/ });
    const ways: [string, (from: string) => Promise<unknown>][] = [
      ["link", (from) => back(page, from).click()],
      ["browser", () => page.goBack()],
      ["Escape", () => page.keyboard.press("Escape")],
    ];
    for (const [way, leave] of ways)
      await test.step(way, async () => {
        await row.click();
        await expect(page).toHaveURL(/\/phone\/second-endpoint$/);
        await expect(heading(page)).toHaveText("Otter Cove");
        await expect(heading(page)).toBeFocused();
        await change(page).click();
        await expect(page).toHaveURL(/\/second-endpoint\/settings$/);
        await expect(heading(page)).toBeFocused();
        await leave("Phone connection");
        await expect(page).toHaveURL(/\/phone\/second-endpoint$/);
        await expect(change(page)).toBeFocused();
        await name.click();
        await expect(page).toHaveURL(/\/second-endpoint\/name$/);
        await expect(heading(page)).toBeFocused();
        await leave("Phone connection");
        await expect(name).toBeFocused();
        // Each way back leaves the same history behind it, or none.
        await page.goto(HOME);
        await row.click();
        await expect(heading(page)).toBeFocused();
        await leave("Phone app");
        await expect(page).toHaveURL(/\/settings\/phone$/);
        await expect(row).toBeFocused();
      });
    // On the main page, Escape does nothing.
    await page.keyboard.press("Escape");
    await expect(page).toHaveURL(/\/settings\/phone$/);
  });

  test("finds the token again after Back, although its row is under Advanced", async ({
    page,
  }) => {
    await new VirtualNodeMock([endpoint()]).install(page);
    await page.goto(HOME);
    await expect(rows(page)).toBeVisible();
    await openDetails(section(page).locator("> details.advanced"));
    const token = section(page).getByRole("link", { name: /^Tailscale token/ });
    await token.click();
    await expect(page).toHaveURL(/\/settings\/phone\/token$/);
    await expect(heading(page)).toBeFocused();
    await page.goBack();
    await expect(token).toBeFocused();
  });

  test("open from a direct link, and lead back without a history", async ({
    page,
  }) => {
    await new VirtualNodeMock([endpoint()]).install(page);
    for (const [path, title, parent] of [
      ["/new", "New phone connection", "Phone app"],
      ["/token", "Tailscale token", "Phone app"],
      ["/fictional-endpoint", "Fictional endpoint", "Phone app"],
      ["/fictional-endpoint/settings", "Change settings", "Phone connection"],
      ["/fictional-endpoint/name", "Tailscale name", "Phone connection"],
      ["/fictional-endpoint/name/new", "New Tailscale name", "Tailscale name"],
    ] as const) {
      await page.goto(`${HOME}${path}`);
      await expect(heading(page)).toHaveText(title);
      await page.reload();
      await expect(heading(page)).toHaveText(title);
      await expect(page.locator("#main details details")).toHaveCount(0);
      await accessible(page);
      await back(page, parent).click();
      await expect(page).toHaveURL(
        new RegExp(`${HOME}${path.slice(0, path.lastIndexOf("/"))}$`),
      );
    }
    await page.goto(`${CONNECTION}/other`);
    await expect(heading(page)).toHaveText("Page not found");
  });

  test("say that a connection is gone, and offer the way back", async ({
    page,
  }) => {
    const mock = new VirtualNodeMock([endpoint(), second]);
    await mock.install(page);
    for (const path of ["", "/settings", "/name", "/name/new"]) {
      await page.goto(`${HOME}/missing${path}`);
      await expect(section(page)).toContainText(
        "This phone connection does not exist.",
      );
      await expect(heading(page)).toBeFocused();
    }
    await accessible(page);
    await page
      .getByRole("link", { name: "Show your phone connections" })
      .click();
    await expect(rows(page)).toHaveCount(2);

    // Someone else deletes it while its page is open.
    await rows(page).filter({ hasText: "Otter Cove" }).click();
    await change(page).focus();
    mock.nodes = [endpoint()];
    await expect(section(page)).toContainText(
      "This phone connection does not exist.",
      { timeout: 9_000 },
    );
    await expect(card(page)).toHaveCount(0);
    await expect(heading(page)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(rows(page)).toHaveCount(1);
    await expect(heading(page)).toBeFocused();
  });

  test("ask before a press on the map discards a form that waits on another page", async ({
    page,
  }) => {
    await serveOne(page);
    await new VirtualNodeMock([endpoint()]).install(page);
    await page.goto(CONNECTION);
    await change(page).click();
    await editor(page).getByLabel("Name", { exact: true }).fill("Half a name");
    await back(page, "Phone connection").click();
    await expect(card(page)).toContainText("changes that are not saved");
    await pressCenter(page);
    await leaving(page).getByRole("button", { name: "Cancel" }).click();
    await expect(card(page)).toContainText("changes that are not saved");
    await pressCenter(page);
    await leaving(page).getByRole("button", { name: "Open the radio" }).click();
    await expect(page).toHaveURL(/selected=barn/);
  });

  test("keep a half-filled form while a person visits another page, until they cancel", async ({
    page,
  }) => {
    const mock = new VirtualNodeMock([endpoint()]);
    await mock.install(page);
    await page.goto(CONNECTION);
    await change(page).click();
    const name = editor(page).getByLabel("Name", { exact: true });
    await name.fill("Half a name");
    // Escape in a field must not leave the page.
    await name.press("Escape");
    await expect(name).toHaveValue("Half a name");
    await back(page, "Phone connection").click();
    await expect(heading(page)).toHaveText("Fictional endpoint");
    await expect(card(page)).toContainText("changes that are not saved");
    // A change beside the open form is part of it, not a conflict.
    await card(page).getByRole("button", { name: "Turn off" }).click();
    await expect(card(page)).toHaveAttribute("data-virtual-node-state", "off");
    await change(page).click();
    await expect(name).toHaveValue("Half a name");
    await editor(page)
      .getByRole("button", { name: "Save", exact: true })
      .click();
    await expect(heading(page)).toHaveText("Half a name");
    expect(mock.requests.at(-1)?.body).toMatchObject({
      name: "Half a name",
      enabled: false,
      revision: 4,
    });

    await change(page).click();
    await name.fill("Dropped");
    await editor(page).getByRole("button", { name: "Cancel" }).click();
    await expect(change(page)).toBeFocused();
    await expect(card(page)).not.toContainText("changes that are not saved");
    await change(page).click();
    await expect(name).toHaveValue("Half a name");

    await page.goto(HOME);
    await page.getByRole("link", { name: "Add another connection" }).click();
    await name.fill("Second phone");
    await back(page, "Phone app").click();
    await expect(
      page.getByRole("link", { name: "Add another connection" }),
    ).toBeFocused();
    await page.getByRole("link", { name: "Add another connection" }).click();
    await expect(name).toHaveValue("Second phone");
  });
});
