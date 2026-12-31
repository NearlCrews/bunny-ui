import { randomUUID } from "node:crypto";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  DirectSource,
  Enrollment,
  MeshCoreSource,
  MqttSource,
  Network,
  SourceMutation,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import {
  expectAccessible,
  expectNoViolations,
  expectReflow,
} from "./page-checks";
import { alert, button, field, freeRadio, HOME, heading } from "./sources-mock";
import {
  backLink,
  moveTo,
  openAdvanced,
  openMapOptions,
  openRadioPage,
  openSettings,
  radioRow,
} from "./workspace-controls";

// These tests use the real server. The answers of a server that nobody can
// make at will are in source-forms.spec.ts and source-access.spec.ts.
const MODULE = /\/assets\/Sources-[^/]+\.js$/;
const DEMONSTRATION =
  "A real connection cannot run beside the fictional data of a demonstration.";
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

const answer = (page: Page, method: string, path: string) =>
  page.waitForResponse(
    (response) =>
      response.request().method() === method &&
      decodeURIComponent(new URL(response.url()).pathname) === `/api/v1${path}`,
  );
const listen = (page: Page, what: "radio" | "server") =>
  page.getByRole("switch", {
    name: what === "server" ? "Listen to this server" : "Use this radio",
    exact: true,
  });

test("keeps keyboard focus in Connections after retrying its list", async ({
  page,
}) => {
  await page.route("**/api/v1/direct/sources", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/v1/meshcore/sources", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/v1/mqtt/sources", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/v1/mqtt/sources", (route) => route.abort("failed"), {
    times: 1,
  });
  await page.goto("/sources");
  const retry = page.getByRole("button", { name: "Try again", exact: true });
  await retry.focus();
  await page.keyboard.press("Enter");
  await expect(retry).toHaveCount(0);
  await expect(heading(page)).toBeFocused();
});

/** Change the server as another person or program does. */
async function write<T>(
  page: Page,
  method: "post" | "put",
  path: string,
  data: object,
): Promise<T> {
  const response = await page.request[method](`/api/v1${path}`, {
    headers: {
      Origin: fixtureMetadata.origin,
      "Idempotency-Key": randomUUID(),
    },
    data,
  });
  expect([201, 202]).toContain(response.status());
  return (await response.json()) as T;
}

async function read<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.status()).toBe(200);
  return (await response.json()) as T;
}

test("adds a server by hand, tests it, watches a radio, and keeps every secret on the server", async ({
  page,
}) => {
  test.setTimeout(120_000);
  const suffix = randomUUID().slice(0, 8);
  const name = `Browser server ${"long".repeat(18)} ${suffix}`;
  const mesh = `Browser mesh ${suffix}`;
  const secret = "fictional-browser-broker-password";
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await openSettings(await opened(page), "Connections");
  await openAdvanced(page);
  await page.getByRole("link", { name: /^Set up by hand/ }).click();
  await expect(heading(page)).toHaveText("Set up by hand");
  await page.getByRole("link", { name: /^Custom MQTT server/ }).click();
  await expect(heading(page)).toHaveText("Custom MQTT server");
  await expect(heading(page)).toBeFocused();
  await field(page, "Name").fill(name);
  await field(page, "Server").fill("127.0.0.1");
  await openAdvanced(page);
  await field(page, "Username").fill("fictional-browser-user");
  await field(page, "Password").fill(secret);
  const encrypted = field(page, "Encrypt the connection");
  await expect(encrypted).toBeChecked();
  await encrypted.uncheck();
  await expect(
    page.getByText(/^Anyone along the way can read the password/),
  ).toBeVisible();
  await field(page, "Port").fill("9");
  await newMesh(page, mesh);
  const made = answer(page, "POST", "/networks");
  const stored = answer(page, "POST", "/mqtt/sources");
  await button(page, "Save").click();
  const network = (await (await made).json()) as Network;
  const response = await stored;
  expect(response.status()).toBe(202);
  expect(response.request().postDataJSON()).toMatchObject({
    network_id: network.id,
    port: 9,
    enabled: false,
    tls: false,
    allow_insecure: true,
  });
  const { id } = (await response.json()) as SourceMutation;
  await expect(page).toHaveURL(new RegExp(`${HOME}/${id}$`));
  await expect(heading(page)).toHaveText(name);
  await expect(listen(page, "server")).not.toBeChecked();
  const inventory = await read<MqttSource[]>(page, "/mqtt/sources");
  expect(inventory.find((row) => row.id === id)?.credentials_set).toBe(true);
  expect(JSON.stringify(inventory)).not.toContain(secret);
  expect(JSON.stringify(inventory)).not.toContain("fictional-browser-user");

  // A channel key goes to the server and never comes back.
  const channelKey = "MDEyMzQ1Njc4OWFiY2RlZg==";
  await moveTo(page, `${HOME}/channels`);
  await expect(button(page, "Add a password")).toBeVisible();
  // With one mesh there is nothing to choose.
  if (await field(page, "Mesh group").count())
    await field(page, "Mesh group").selectOption(network.id);
  await expect(
    page.getByText("No passwords yet.", { exact: true }),
  ).toBeVisible();
  await button(page, "Add a password").click();
  await field(page, "Channel").fill(`Browser ${suffix}`);
  await field(page, "Password").fill(channelKey);
  const keyed = answer(page, "PUT", `/networks/${network.id}/channels`);
  await button(page, "Save password").click();
  expect((await keyed).status()).toBe(200);
  await expect(
    page.getByRole("list", { name: "Channel passwords", exact: true }),
  ).toContainText("Password saved");
  expect(
    JSON.stringify(await read(page, `/networks/${network.id}/channels`)),
  ).not.toContain(channelKey);

  await moveTo(page, `${HOME}/${id}`);
  const details = await openAdvanced(page);
  // The new key made a new version, and a test belongs to one version.
  await expect(
    details.locator("dt:has-text('Version of these settings') + dd"),
  ).toHaveText("2");
  await button(page, "Test the connection").click();
  await expect(
    page.getByRole("status").filter({ hasText: "The test failed." }),
  ).toBeVisible({ timeout: 30_000 });
  await field(page, "Radio ID").fill("!1a2b3c4d");
  const enrolled = answer(page, "POST", `/mqtt/sources/${id}/nodes`);
  await button(page, "Watch this radio").click();
  expect((await enrolled).status()).toBe(202);
  await expect(
    page
      .getByRole("status")
      .filter({ hasText: "BunnyUI now lists !1a2b3c4d." }),
  ).toBeVisible();
  for (const width of [320, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expectAccessible(page);
  }

  // The fictional radios of this server exclude a real connection.
  const refused = answer(page, "PUT", `/mqtt/sources/${id}`);
  await listen(page, "server").click();
  expect((await refused).status()).toBe(409);
  await expect(alert(page)).toContainText(DEMONSTRATION);
  await expect(listen(page, "server")).not.toBeChecked();

  // Another program changes the settings while the form is open.
  await button(page, "Change settings").click();
  await openAdvanced(page);
  await field(page, "Username").fill("fictional-replacement-user");
  await field(page, "Password").fill("fictional-replacement-password");
  const current = (await read<MqttSource[]>(page, "/mqtt/sources")).find(
    (row) => row.id === id,
  );
  if (!current) throw new Error("The server connection was not stored");
  await write(page, "put", `/mqtt/sources/${id}`, {
    ...current.settings,
    revision: current.revision,
    name: `Changed elsewhere ${suffix}`,
  });
  const conflict = answer(page, "PUT", `/mqtt/sources/${id}`);
  await button(page, "Save").click();
  expect((await conflict).status()).toBe(409);
  await expect(alert(page)).toContainText("Someone else changed this");
  await expect(field(page, "Username")).toHaveValue("");
  await expect(field(page, "Password")).toHaveValue("");
  await button(page, "Show the current settings").click();
  await expect(heading(page)).toHaveText(`Changed elsewhere ${suffix}`);

  const browserState = await page.evaluate(
    () => JSON.stringify(localStorage) + JSON.stringify(sessionStorage),
  );
  for (const value of [secret, "fictional-replacement-password", channelKey])
    expect(browserState).not.toContain(value);
  expect(pageErrors).toEqual([]);
});

test("finds a watched radio, and gives it a place on the map by hand", async ({
  page,
}) => {
  test.setTimeout(60_000);
  const suffix = randomUUID().slice(0, 8);
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const network = await write<Network>(page, "post", "/networks", {
    name: `Watched mesh ${suffix}`,
  });
  const receipt = await write<SourceMutation>(page, "post", "/mqtt/sources", {
    name: `Watching server ${suffix}`,
    network_id: network.id,
    hostname: "mqtt.example.invalid",
    topics: ["msh/US/2/e/#"],
    enabled: false,
  });
  const enrolled = await write<Enrollment>(
    page,
    "post",
    `/mqtt/sources/${receipt.id}/nodes`,
    { native_id: "!1a2b3c4d" },
  );

  await page.goto("/nodes");
  const filters = await openMapOptions(page);
  await page.getByLabel("Radio", { exact: true }).fill("!1a2b3c4d");
  await page.getByLabel("Mesh group", { exact: true }).selectOption(network.id);
  const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000)
    .toISOString()
    .slice(0, 16);
  await page.getByLabel("Until (EST)").fill(tomorrow);
  const controlBounds = await page
    .locator(".mesh-filter-grid input, .mesh-filter-grid select")
    .evaluateAll((controls) =>
      controls.map((control) => {
        const box = control.getBoundingClientRect();
        const field = control.closest(".ui-field")?.getBoundingClientRect();
        return {
          id: control.id,
          left: box.left,
          right: box.right,
          top: box.top,
          bottom: box.bottom,
          fieldLeft: field?.left,
          fieldRight: field?.right,
        };
      }),
    );
  expect(controlBounds.length).toBeGreaterThanOrEqual(6);
  for (const [index, control] of controlBounds.entries()) {
    expect(control.fieldLeft, control.id).toBeDefined();
    expect(control.fieldRight, control.id).toBeDefined();
    expect(control.left, control.id).toBeGreaterThanOrEqual(
      (control.fieldLeft ?? 0) - 1,
    );
    expect(control.right, control.id).toBeLessThanOrEqual(
      (control.fieldRight ?? 0) + 1,
    );
    for (const sibling of controlBounds.slice(index + 1)) {
      const intersectionWidth =
        Math.min(control.right, sibling.right) -
        Math.max(control.left, sibling.left);
      const intersectionHeight =
        Math.min(control.bottom, sibling.bottom) -
        Math.max(control.top, sibling.top);
      expect(
        intersectionWidth > 1 && intersectionHeight > 1,
        `${control.id} overlaps ${sibling.id}`,
      ).toBe(false);
    }
  }
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect(filters).toContainText(`${tomorrow.replace("T", " ")}:00 EST`);
  const watchedNode = radioRow(page, /!1a2b3c4d/);
  await expect(watchedNode).toHaveCount(1);
  await watchedNode.click();
  const inspector = await openRadioPage(page, "Details");
  await expect(
    inspector.getByRole("heading", { name: "Newest readings", exact: true }),
  ).toBeVisible();
  await expect
    .poll(async () => {
      const response = await page.request.get(
        `/api/v1/workspace?node=${encodeURIComponent(enrolled.node_id)}`,
      );
      const result = (await response.json()) as Workspace;
      return result.nodes.find((node) => node.id === enrolled.node_id)
        ?.position;
    })
    .toBeNull();
  await backLink(page).click();
  await openRadioPage(page, "Place on the map");
  await expect(inspector).toContainText(
    "BunnyUI does not know where this radio is.",
  );
  await inspector.getByLabel("Latitude", { exact: true }).fill("0");
  await inspector.getByLabel("Longitude", { exact: true }).fill("10");
  const override = page.waitForResponse(
    (response) =>
      response.request().method() === "PUT" &&
      decodeURIComponent(new URL(response.url()).pathname) ===
        `/api/v1/nodes/${enrolled.node_id}/position-override`,
  );
  await inspector
    .getByRole("button", { name: "Put it here", exact: true })
    .click();
  expect((await override).status()).toBe(202);
  await expect(
    inspector.getByRole("status").filter({ hasText: "The radio is moved." }),
  ).toBeVisible();
  await expect(inspector).toContainText("This place was set by hand.");
  await expect(inspector).toContainText("0.00000, 10.00000");
  const removal = page.waitForResponse(
    (response) =>
      response.request().method() === "DELETE" &&
      decodeURIComponent(new URL(response.url()).pathname) ===
        `/api/v1/nodes/${enrolled.node_id}/position-override`,
  );
  await inspector
    .getByRole("button", { name: "Take it off the map", exact: true })
    .click();
  expect((await removal).status()).toBe(202);
  await expect(
    inspector
      .getByRole("status")
      .filter({ hasText: "The place that was set by hand is removed." }),
  ).toBeVisible();
  await expect(inspector).toContainText(
    "BunnyUI does not know where this radio is.",
  );
  expect(pageErrors).toEqual([]);
});

test("loads the pages only when they open, and recovers from a failed download", async ({
  page,
}) => {
  let downloads = 0;
  let failDownload = true;
  let release = (): void => undefined;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(MODULE, async (route) => {
    downloads += 1;
    if (failDownload) await route.abort("failed");
    else {
      await released;
      await route.continue();
    }
  });
  await page.goto("/nodes");
  await expect(
    page.getByRole("heading", { name: "All radios", exact: true }),
  ).toBeVisible();
  expect(downloads).toBe(0);
  await moveTo(page, HOME);
  const feature = page.getByRole("region", {
    name: "Set up by hand",
    exact: true,
  });
  await expect(feature.getByRole("alert")).toContainText(
    "Check the connection, and try again.",
  );
  expect(downloads).toBeGreaterThan(0);
  const failed = downloads;
  failDownload = false;
  await feature.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(feature.getByRole("status")).toHaveText(
    "Loading Set up by hand…",
  );
  await expect(feature).toBeFocused();
  release();
  await expect(
    page.getByRole("list", { name: "Ways to set up by hand", exact: true }),
  ).toBeVisible();
  await expect(heading(page)).toBeFocused();
  expect(downloads).toBeGreaterThan(failed);
});

test("does not open the pages, or read any settings, after a person left during the download", async ({
  page,
}) => {
  let release = (): void => undefined;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  const reads: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/v1\/(mqtt|direct|meshcore)\/sources$/.test(request.url()))
      reads.push(request.url());
  });
  await page.route(MODULE, async (route) => {
    await released;
    await route.continue();
  });
  await openSettings(await opened(page), "Connections");
  await openAdvanced(page);
  await page.getByRole("link", { name: /^Set up by hand/ }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Loading Set up by hand…" }),
  ).toBeVisible();
  // The list of connections has read them already.
  const earlier = reads.length;
  await moveTo(page, "/nodes");
  await expect(
    page.getByRole("heading", { name: "All radios", exact: true }),
  ).toBeVisible();
  const loaded = page.waitForResponse((response) =>
    MODULE.test(new URL(response.url()).pathname),
  );
  release();
  const compiled = await loaded;
  expect(compiled.status()).toBe(200);
  await compiled.finished();
  await page.evaluate(async (url) => {
    await import(url);
  }, compiled.url());
  const ways = page.getByRole("list", {
    name: "Ways to set up by hand",
    exact: true,
  });
  await expect(ways).toHaveCount(0);
  expect(reads.length).toBe(earlier);
  await moveTo(page, HOME);
  await expect(ways).toBeVisible();
  // One read of each kind of connection.
  await expect.poll(() => reads.length).toBe(earlier + 3);
});

test("keeps the focus on the heading while the settings of a page arrive late", async ({
  page,
}) => {
  let release = (): void => undefined;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.goto("/sources");
  await expect(heading(page)).toHaveText("Connections");
  await page.route("**/api/v1/networks", async (route) => {
    await released;
    await route.continue();
  });
  await openAdvanced(page);
  await page.getByRole("link", { name: /^Set up by hand/ }).click();
  await page.getByRole("link", { name: /^Custom MQTT server/ }).click();
  await expect(heading(page)).toHaveText("Custom MQTT server");
  await expect(heading(page)).toBeFocused();
  await expect(page.locator("#main form")).toHaveCount(0);
  release();
  await expect(page.locator("#main form")).toBeVisible();
  await expect(heading(page)).toBeFocused();
});

test("saves a radio turned off, and asks whether it is free before it connects", async ({
  page,
}) => {
  const name = `Synthetic radio ${randomUUID().slice(0, 8)}`;
  await page.goto(`${HOME}/new-radio`);
  await field(page, "Name").fill(name);
  await page
    .getByRole("radio", { name: "Wi-Fi or network", exact: true })
    .check();
  await field(page, "Address").fill("radio.example.invalid");
  await field(page, "Radio ID").fill("!1234abcd");
  const created = answer(page, "POST", "/direct/sources");
  await button(page, "Save").click();
  const response = await created;
  expect(response.status()).toBe(202);
  expect(response.request().postDataJSON()).toMatchObject({
    enabled: false,
    expected_node_id: "!1234abcd",
    transport: "tcp",
  });
  const { id } = (await response.json()) as SourceMutation;
  await expect(heading(page)).toHaveText(name);
  await expect(listen(page, "radio")).not.toBeChecked();
  await listen(page, "radio").click();
  await expect(freeRadio(page)).toContainText(
    "This connection is not encrypted",
  );
  const refused = answer(page, "PUT", `/direct/sources/${id}`);
  await freeRadio(page)
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  expect((await refused).status()).toBe(409);
  await expect(alert(page)).toContainText(DEMONSTRATION);
  await expect(listen(page, "radio")).not.toBeChecked();
  const rows = await read<DirectSource[]>(page, "/direct/sources");
  expect(rows.find((row) => row.id === id)?.settings.enabled).toBe(false);

  // Deleting asks first, and a lost answer does not make it uncertain for long.
  const remove = button(page, "Delete connection");
  const dialog = page.getByRole("dialog", { name: `Delete ${name}?` });
  const confirm = dialog.getByRole("button", { name: "Delete connection" });
  await remove.click();
  await expect(dialog).toContainText("The radio itself does not change.");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(remove).toBeFocused();
  // A new list would close the dialog before the second press.
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/direct/sources", async (route) => {
    await held;
    await route.continue();
  });
  const keys: (string | undefined)[] = [];
  await page.route(
    `**/api/v1/sources/${id}?revision=*`,
    async (route) => {
      keys.push(route.request().headers()["idempotency-key"]);
      await route.fetch();
      await route.abort("failed");
    },
    { times: 1 },
  );
  await remove.click();
  await confirm.click();
  await expect(dialog).toContainText("BunnyUI could not confirm this.");
  const deleted = answer(page, "DELETE", `/sources/${id}`);
  await confirm.click();
  const second = await deleted;
  release();
  expect(second.status()).toBe(202);
  expect(second.request().headers()["idempotency-key"]).toBe(keys[0]);
  await expect(page).toHaveURL(/\/sources$/);
  await expect(heading(page)).toHaveText("Connections");
  await expect(heading(page)).toBeFocused();
  await expect(page.locator("#main")).not.toContainText(name);
  const left = await read<DirectSource[]>(page, "/direct/sources");
  expect(left.some((row) => row.id === id)).toBe(false);
});

test("says that a new connection is gone when its deletion got no answer", async ({
  page,
}) => {
  const name = `Synthetic radio ${randomUUID().slice(0, 8)}`;
  await page.goto(`${HOME}/new-radio`);
  await field(page, "Name").fill(name);
  await page
    .getByRole("radio", { name: "Wi-Fi or network", exact: true })
    .check();
  await field(page, "Address").fill("radio.example.invalid");
  await field(page, "Radio ID").fill("!1234abcd");
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText(name);
  await page.route(
    "**/api/v1/sources/*?revision=*",
    async (route) => {
      await route.fetch();
      await route.abort("failed");
    },
    { times: 1 },
  );
  await button(page, "Delete connection").click();
  await page
    .getByRole("dialog", { name: `Delete ${name}?` })
    .getByRole("button", { name: "Delete connection" })
    .click();
  // The next list no longer has it, and the page must not wait for it.
  await expect(page.locator("#main")).toContainText(
    "This connection does not exist.",
    { timeout: 40_000 },
  );
});

test("stores a MeshCore radio once through a lost answer and a refused repeat", async ({
  page,
}) => {
  const name = `Uncertain MeshCore ${randomUUID().slice(0, 8)}`;
  const publicKey = `${randomUUID()}${randomUUID()}`.replaceAll("-", "");
  const submissions: { key: string; body: unknown }[] = [];
  await page.route("**/api/v1/meshcore/sources", async (route) => {
    const request = route.request();
    if (request.method() !== "POST") return route.continue();
    submissions.push({
      key: request.headers()["idempotency-key"] ?? "",
      body: request.postDataJSON(),
    });
    if (submissions.length === 1) {
      expect((await route.fetch()).status()).toBe(202);
      await route.abort("failed");
    } else if (submissions.length === 2) {
      // The server refuses a foreign origin before it looks for a repeat.
      const refused = await route.fetch({
        headers: {
          ...request.headers(),
          origin: "https://foreign.example.invalid",
        },
      });
      expect(await refused.json()).toMatchObject({ code: "origin_denied" });
      await route.fulfill({ response: refused });
    } else await route.continue();
  });
  await page.goto(`${HOME}/new-meshcore`);
  await field(page, "Name").fill(name);
  await page
    .getByRole("radio", { name: "Wi-Fi or network", exact: true })
    .check();
  await field(page, "Address").fill("uncertain.example.invalid");
  await field(page, "Public key").fill(publicKey);
  await openAdvanced(page);
  await newMesh(page, name);
  await button(page, "Save").click();
  await expect(alert(page)).toContainText("could not confirm");
  await expect(field(page, "Name")).toBeDisabled();
  await button(page, "Save again").click();
  await expect.poll(() => submissions.length).toBe(2);
  await expect(button(page, "Save again")).toBeEnabled();
  await expect(field(page, "Name")).toBeDisabled();
  await button(page, "Save again").click();
  await expect(heading(page)).toHaveText(name);
  expect(submissions).toHaveLength(3);
  expect(submissions[0]?.key).toMatch(/^[0-9a-f-]{36}$/);
  expect(submissions[1]).toEqual(submissions[0]);
  expect(submissions[2]).toEqual(submissions[0]);
  const rows = await read<MeshCoreSource[]>(page, "/meshcore/sources");
  const stored = rows.filter(
    (row) => row.settings.expected_public_key === publicKey,
  );
  expect(stored).toHaveLength(1);
  expect(stored[0]?.settings).toMatchObject({ name, enabled: false });
});

test("shows examples of connections in the catalog without any request", async ({
  page,
}) => {
  const requests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/"))
      requests.push(request.url());
  });
  await page.goto("/catalog");
  const replacement = page.getByLabel("Replacement password example", {
    exact: true,
  });
  await replacement.fill("fictional-local-example");
  await page
    .getByRole("button", { name: "Clear replacement example", exact: true })
    .click();
  await expect(replacement).toHaveValue("");
  await expect(
    page.getByRole("status").filter({ hasText: "No credential was saved." }),
  ).toBeVisible();

  const example = page.getByTestId("catalog-source");
  const kind = page.getByLabel("Kind of connection", { exact: true });
  const reported = page.getByLabel("Reported state", { exact: true });
  const state = example.getByRole("status");
  await expect(state).toHaveText("Connected");
  await reported.selectOption("Radio does not answer");
  await expect(state).not.toHaveText("Connected");
  await kind.selectOption("MeshCore repeater");
  await reported.selectOption("Packet log is empty");
  await expect(example).toContainText("MeshCore");
  await expect(example).not.toContainText("packet_log_unobserved");
  await reported.selectOption("Turned off");
  await expect(state).toHaveText("Turned off");

  // A round choice stays small beside its text.
  await page
    .getByRole("button", { name: "Load 5,000-node rendering example" })
    .click();
  const choice = await page
    .locator('input[name="catalog-render-mode"]')
    .first()
    .boundingBox();
  expect(choice?.width ?? 999).toBeLessThanOrEqual(24);
  expect(choice?.height ?? 999).toBeLessThanOrEqual(24);
  for (const width of [1440, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expectReflow(page);
    // Some examples show a loading state on purpose.
    await expectNoViolations(page);
  }
  expect(requests).toEqual([]);
});

/** Without a mesh of the right kind, the form asks only for a name. */
async function newMesh(page: Page, name: string): Promise<void> {
  const wanted = field(page, "Name of the new mesh group");
  if (!(await wanted.isVisible()))
    await field(page, "Mesh group").selectOption({
      label: "A new group",
    });
  await wanted.fill(name);
}

async function opened(page: Page): Promise<Page> {
  await page.goto("/settings");
  return page;
}
