import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { expectAccessible, withPermissions } from "./page-checks";
import { problem } from "./rules-mock";
import {
  alert,
  button,
  companion,
  field,
  HOME,
  heading,
  mockPermissions,
  openSource,
  radio,
  readOnly,
  SourceService,
  server,
} from "./sources-mock";
import {
  moveTo,
  openAdvanced,
  openMapOptions,
  openSettings,
  refreshObservations,
} from "./workspace-controls";

const DENIED = "Your account or key is not allowed to do that.";
const ADDRESS = "companion.example.invalid";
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

/** A finished request of the page orders what follows after its earlier work. */
const roundTrip = (page: Page): Promise<boolean> =>
  page.evaluate(async () => (await fetch("/api/v1/setup/status")).ok);
/** Refuses every change of a connection. */
const refuseChanges = (service: SourceService): void => {
  service.onwrite = async (route) => {
    await problem(route, 403, "permission_denied", DENIED);
    return true;
  };
};
/** The full details of the connection stand on its page. */
const showsAddress = async (page: Page): Promise<void> => {
  await openAdvanced(page);
  await expect(page.locator("#main")).toContainText(ADDRESS);
};

test("shows an account without admin access no settings, and asks for none", async ({
  page,
}) => {
  await withPermissions(page, ["observe:read"]);
  const service = new SourceService();
  service.direct = [radio()];
  await service.install(page);
  for (const [address, title] of [
    ["", "Set up by hand"],
    ["/new-radio", "Connection"],
    ["/new-server", "Connection"],
    ["/channels", "Connection"],
    ["/fictional-radio", "Connection"],
  ] as const) {
    await page.goto(`${HOME}${address}`);
    await expect(readOnly(page)).toBeVisible();
    await expect(heading(page)).toHaveText(title);
    await expect(page.locator("#main form")).toHaveCount(0);
    await expect(page.locator("#main .link-row")).toHaveCount(0);
    await expect(page.getByRole("switch")).toHaveCount(0);
    await expect(page.locator("#main")).not.toContainText("example.invalid");
  }
  // What everybody may know about a connection of the snapshot.
  await openSettings(page, "Connections");
  await page
    .getByRole("list", { name: "Connections", exact: true })
    .getByRole("link")
    .first()
    .click();
  await expect(readOnly(page)).toBeVisible();
  await expect(page.locator("#main")).toContainText("ID in BunnyUI");
  expect(service.reads).toEqual([]);
  await page.setViewportSize({ width: 320, height: 800 });
  await expectAccessible(page);
});

test("keeps the form when only this change is refused, and closes it when the list is", async ({
  page,
}) => {
  await page.clock.install();
  let granted = ["observe:read", "radio:command", "admin"];
  const { checks, answered } = await mockPermissions(page, () => granted);
  const service = new SourceService();
  service.direct = [radio()];
  await service.install(page);
  refuseChanges(service);
  await openSource(page, radio(), true);
  await field(page, "Name").fill("Unsaved name");
  await openAdvanced(page);
  const commands = field(
    page,
    "Send traceroutes and requests over the radio's MQTT",
  );
  await commands.check();
  await field(page, "Be the MQTT Client Proxy of this radio").check();
  await field(page, "Server").fill("mqtt.example.invalid");
  const before = checks();
  await button(page, "Save").click();
  await expect(alert(page)).toHaveText(
    "Your account is not allowed to change this.",
  );
  await expect.poll(answered).toBe(before + 1);
  expect(service.writes[0]?.body).toMatchObject({
    mqtt_command_radio: true,
    mqtt_proxy_enabled: true,
    mqtt_proxy_broker: "mqtt.example.invalid:8883",
  });
  await expect(field(page, "Name")).toHaveValue("Unsaved name");
  await expect(readOnly(page)).toHaveCount(0);

  // The answers stay when the account loses only the right to send.
  granted = ["observe:read", "admin"];
  await button(page, "Save").click();
  await expect.poll(answered).toBe(before + 2);
  await expect(page.locator("#main")).toContainText(
    "your account also needs permission to send radio commands",
  );
  await expect(button(page, "Save")).toBeDisabled();
  await expect(field(page, "Name")).toHaveValue("Unsaved name");
  await expect(readOnly(page)).toHaveCount(0);

  // The list needs only admin access, so its refusal means that it is gone.
  service.onread = async (route, path) => {
    if (path !== "/direct/sources") return false;
    await problem(route, 403, "permission_denied", DENIED);
    return true;
  };
  await page.clock.fastForward(31_000);
  await expect(readOnly(page)).toBeVisible();
  await expect(field(page, "Name")).toHaveCount(0);
  await expect(page.locator("#main")).not.toContainText("example.invalid");
  await expect(heading(page)).toBeFocused();
});

test("does not let an account without radio access change a radio that sends", async ({
  page,
}) => {
  await withPermissions(page, ["observe:read", "admin"]);
  const service = new SourceService();
  service.direct = [radio({ mqtt_command_radio: true })];
  await service.install(page);
  await openSource(page, radio(), true);
  await expect(page.locator("#main")).toContainText(
    "your account also needs permission to send radio commands",
  );
  await expect(field(page, "Name")).toBeDisabled();
  await expect(button(page, "Save")).toBeDisabled();
  await expect(button(page, "Cancel")).toBeEnabled();
  await expect(
    page.getByRole("group", { name: "MQTT of this radio" }),
  ).toHaveCount(0);
});

for (const kind of ["a new radio", "a saved radio"])
  test(`clears the settings when the refusal of ${kind} follows a loss of admin access`, async ({
    page,
  }) => {
    let admin = true;
    const account = await mockPermissions(page, (all) =>
      admin ? all : ["observe:read"],
    );
    const service = new SourceService();
    service.direct = [radio()];
    service.servers = [server()];
    await service.install(page);
    refuseChanges(service);
    if (kind === "a new radio") {
      await page.goto(`${HOME}/new-radio`);
      await field(page, "Name").fill("Unsaved radio");
      await field(page, "Address").fill("unsaved.example.invalid");
      await field(page, "Radio ID").fill("!1234abcd");
    } else await openSource(page, radio(), true);
    admin = false;
    await button(page, "Save").click();
    await expect(readOnly(page)).toBeVisible();
    await expect(page.locator("#main form")).toHaveCount(0);
    await expect(page.locator("#main")).not.toContainText("example.invalid");
    await expect(heading(page)).toBeFocused();
    const reads = service.reads.length;
    await refreshObservations(page);
    await roundTrip(page);
    // A check that is still open would see the access that returns below.
    await expect.poll(() => account.checks() - account.answered()).toBe(0);
    expect(service.reads).toHaveLength(reads);

    admin = true;
    await refreshObservations(page);
    await expect(readOnly(page)).toHaveCount(0);
    await expect.poll(() => service.reads.length).toBeGreaterThan(reads);
  });

test("does not trust a check of the account that began before a refusal", async ({
  page,
}) => {
  await page.clock.install();
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  // The account keeps its permissions the whole time.
  let checks = 0;
  let answered = 0;
  let hold = false;
  let release = (): void => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/auth/me", async (route) => {
    checks += 1;
    const wait = hold;
    hold = false;
    const response = await route.fetch();
    if (wait) await released;
    await route.fulfill({ response });
    answered += 1;
  });
  await page.goto("/map");
  await openMapOptions(page);
  const before = checks;
  try {
    hold = true;
    await refreshObservations(page);
    await expect.poll(() => checks).toBe(before + 1);
    await moveTo(page, `${HOME}/fictional-companion`);
    await showsAddress(page);
    service.onread = async (route) => {
      await problem(route, 403, "permission_denied", DENIED);
      return true;
    };
    await page.clock.fastForward(31_000);
    await expect(readOnly(page)).toBeVisible();
    await expect(page.locator("#main")).not.toContainText(ADDRESS);
    await expect.poll(() => checks).toBe(before + 2);
    await expect.poll(() => answered).toBe(before + 1);
  } finally {
    release();
  }
  await expect.poll(() => answered).toBe(before + 2);
  service.onread = async () => false;
  const reads = service.reads.length;
  await roundTrip(page);
  await page.clock.fastForward(31_000);
  await roundTrip(page);
  await expect(readOnly(page)).toBeVisible();
  expect(service.reads).toHaveLength(reads);
  expect(checks).toBe(before + 2);

  await button(page, "Check access again").click();
  await showsAddress(page);
  await expect(readOnly(page)).toHaveCount(0);
  expect(checks).toBe(before + 3);
});

test("asks again on request, although an older check is still open", async ({
  page,
}) => {
  await page.clock.install();
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  await page.route("**/api/v1/plugins", (route) =>
    problem(route, 403, "permission_denied", DENIED),
  );
  let checks = 0;
  let answered = 0;
  let hold = false;
  const releases: (() => void)[] = [];
  await page.route("**/api/v1/auth/me", async (route) => {
    checks += 1;
    const wait = hold;
    const response = await route.fetch();
    if (wait) await new Promise<void>((resolve) => releases.push(resolve));
    await route.fulfill({ response });
    answered += 1;
  });
  await openSource(page, companion());
  await showsAddress(page);
  const before = checks;
  const already = answered;
  try {
    // A refusal on another page starts a check that cannot restore access.
    hold = true;
    await openSettings(page, "Plugins");
    await expect.poll(() => releases.length).toBe(1);
    await moveTo(page, `${HOME}/fictional-companion`);
    await showsAddress(page);
    service.onread = async (route) => {
      await problem(route, 403, "permission_denied", DENIED);
      return true;
    };
    await page.clock.fastForward(31_000);
    await expect(readOnly(page)).toBeVisible();
    await roundTrip(page);
    expect(checks).toBe(before + 1);
    service.onread = async () => false;
    const reads = service.reads.length;

    await button(page, "Check access again").click();
    await expect.poll(() => releases.length).toBe(2);
    releases[0]?.();
    await expect.poll(() => answered).toBe(already + 1);
    await roundTrip(page);
    await expect(readOnly(page)).toBeVisible();
    expect(service.reads).toHaveLength(reads);

    releases[1]?.();
    await showsAddress(page);
    await expect(readOnly(page)).toHaveCount(0);
    expect(checks).toBe(before + 2);
  } finally {
    hold = false;
    for (const release of releases) release();
  }
});

test("keeps admin access after a refusal that has another reason", async ({
  page,
}) => {
  const { checks } = await mockPermissions(page, (all) => all);
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  service.onwrite = async (route) => {
    await problem(route, 403, "origin_denied", "Not from this address.");
    return true;
  };
  await openSource(page, companion(), true);
  const before = checks();
  await button(page, "Save").click();
  await expect(alert(page)).toHaveText("Not from this address.");
  await expect(field(page, "Name")).toBeEnabled();
  await expect(readOnly(page)).toHaveCount(0);
  await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
    "inert",
    "",
  );
  expect(checks()).toBe(before);
});
