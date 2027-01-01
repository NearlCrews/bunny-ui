import { expect, type Page, test } from "@playwright/test";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  expectAccessible,
  expectLargeText,
  expectSimple,
  tabTo,
  withPermissions,
} from "./page-checks";
import { change, own, radio, serve } from "./radio-mesh";
import {
  bluetoothAddress,
  CABIN,
  CHECK,
  foundRadio,
  HOME,
  known,
  radioCheck,
  type SetupServer,
  SOURCE,
  serveSetup,
} from "./radio-setup-mock";
import { RuleService } from "./rules-mock";
import {
  backLink,
  openAdvanced,
  openDetails,
  openSettings,
  radioRow,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";
import { makeSnapshot } from "./workspace-data";

const signIn = renewedSignIn();

test.use({ viewport: { width: 1280, height: 800 }, locale: "en-US" });

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.addInitScript(() =>
    localStorage.setItem("bunnyui.basemap", "none"),
  );
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const heading = (page: Page) => page.locator("#page-heading");
const row = (page: Page, name: RegExp | string) =>
  page.locator("#main .link-row").filter({ hasText: name });
const said = (page: Page) =>
  page.locator(".connection-step > .sr-only[role=status]");
const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });

async function openCheck(
  page: Page,
  check: SetupServer["check"],
  extra: Partial<SetupServer> = {},
): Promise<SetupServer> {
  const server = await serveSetup(page, { check, ...extra });
  await page.goto(`/sources/add/${CHECK}`);
  return server;
}

test("leads from an empty map to a connected USB radio and three alerts with the main button only", async ({
  page,
}) => {
  // The real server adds these alerts with the first radio, as its own tests show.
  await new RuleService().install(page);
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3")] },
  });
  const mesh = await serve(page, { nodes: [] }, "none");
  await page.goto("/map");
  await page
    .getByRole("link", { name: "Connect a radio", exact: true })
    .click();
  await expect(page).toHaveURL(/\/sources\/add$/);
  await expect(heading(page)).toHaveText("What do you want to connect?");
  const pick = button(page, "Connect Heltec V3 Serial ends in 4C1F");
  await expect(pick).toBeVisible();
  // Looking reads names only. Nothing is opened before the pick.
  await expect(button(page, "Connect something else")).toBeVisible();
  expect(server.writes).toEqual([]);

  await pick.click();
  await expect(page).toHaveURL(new RegExp(`/sources/add/${CHECK}$`));
  await expect(heading(page)).toHaveText("Connecting to your radio");
  expect(server.writes).toMatchObject([
    {
      path: "checks",
      body: {
        transport: "serial",
        endpoint: "/dev/serial/by-id/usb-Heltec_V3",
      },
    },
  ]);
  expect(server.writes[0]?.key).toBeTruthy();

  // The press named the radio on the cable, so there is no second question.
  server.check = radioCheck("found", known);
  await expect(heading(page)).toHaveText("Connecting to Harbor Light");
  expect(server.writes).toHaveLength(2);
  expect(server.writes.at(-1)).toMatchObject({
    path: `checks/${CHECK}/connection`,
    body: { name: "Harbor Light" },
  });

  server.direct = "connected";
  await expect(heading(page)).toHaveText("Harbor Light is connected");
  await expect(heading(page)).toBeFocused();
  await expect(said(page)).toHaveText("Harbor Light is connected.");
  await change(page, mesh, {
    data: {
      nodes: [
        { ...own, name: "Harbor Light" },
        radio("creek", "Creek", [-83.02, 42.01]),
      ],
    },
    source: "connected",
  });
  // The steps speak for the connection, and the map behind them stays still.
  await expect(page.locator(".connection-step")).toContainText(
    "BunnyUI knows about 2 radios.",
  );
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-node-count", "0");
  await expect(page.locator(".connection-text")).toHaveCount(0);
  await page.getByRole("link", { name: "See my mesh" }).click();
  await expect(page).toHaveURL(/\/map$/);
  await expect(surface).toHaveAttribute("data-node-count", "2");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await expect(radioRow(page, /Creek/)).toBeVisible();
  await page.getByRole("link", { name: /^Show all/ }).click();
  await expect(page.getByRole("list", { name: "Your radios" })).toContainText(
    "Harbor Light",
  );
  await openSettings(page, "Alerts");
  const alerts = page.getByRole("list", { name: "Your alerts" });
  await expect(alerts.getByRole("switch", { checked: true })).toHaveCount(3);
});

/** A promise, and the function that keeps it. */
function held(): { until: Promise<void>; release: () => void } {
  let release = (): void => undefined;
  const until = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { until, release };
}

const wifi = foundRadio("HILL", {
  transport: "tcp",
  endpoint: "192.168.1.50",
  serial_ending: null,
});

test("adds a late radio of the network below the others", async ({ page }) => {
  const { until, release } = held();
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3"), wifi] },
    holdNetwork: until,
  });
  await page.goto("/sources/add");
  const first = row(page, "Connect Heltec V3");
  await expect(first).toBeVisible();
  await expect(page.getByText("Looking for radios…")).toBeVisible();
  const before = await first.boundingBox();
  release();
  await expect(row(page, "Connect HILL")).toContainText("192.168.1.50");
  const others = button(page, "Connect something else");
  await expect(others).toBeVisible();
  expect(await first.boundingBox()).toEqual(before);
  await expect(page.locator("#main .link-row").first()).toContainText(
    "Heltec V3",
  );
  await expect(said(page)).toHaveText("BunnyUI found 2.");
  expect(server.writes).toEqual([]);

  await others.click();
  await expect(heading(page)).toBeFocused();
  await expect(row(page, "Connect")).toHaveCount(0);
  await row(page, "Public MQTT server").click();
  await expect(page).toHaveURL(/\/sources\/add\/internet$/);
});

test("says what to do when it finds nothing, and nothing when it cannot look", async ({
  page,
}) => {
  const server = await serveSetup(page);
  await page.goto("/sources/add");
  await expect(row(page, "USB cable")).toContainText(
    "None found. Try another cable",
  );
  await expect(row(page, "Wi-Fi")).toContainText(
    "None found. Enter its address",
  );
  await expect(said(page)).toHaveText("No radio found.");
  server.search.state = "not_set_up";
  await page.reload();
  await expect(row(page, "Wi-Fi")).toContainText(
    "A radio on your home network",
  );
  await expect(said(page)).toHaveText("");
  await row(page, "USB cable").click();
  await expect(page.locator("#main")).toContainText(
    "./deploy/compose.sh up --usb",
  );
});

for (const [why, radios, extra, check] of [
  ["it is on the network", [wifi], {}, {}],
  [
    "there are several meshes",
    [foundRadio("A")],
    { networks: [HOME, CABIN] },
    {},
  ],
  [
    "it had a connection before",
    [foundRadio("A", { source_name: "Otter Cove" })],
    {},
    {},
  ],
  [
    "its history shows after the check",
    [foundRadio("A")],
    {},
    { network_id: "home" },
  ],
  [
    "two boards have one name",
    [
      foundRadio("A"),
      foundRadio("A", { endpoint: "/dev/serial/by-id/usb-two" }),
    ],
    {},
    {},
  ],
] as [
  string,
  ReturnType<typeof foundRadio>[],
  Partial<SetupServer>,
  Partial<NonNullable<SetupServer["check"]>>,
][])
  test(`still asks about a radio when ${why}`, async ({ page }) => {
    const server = await serveSetup(page, {
      search: { state: "ready", radios },
      ...extra,
    });
    await page.goto("/sources/add");
    await row(page, "Connect").first().click();
    await expect(heading(page)).toHaveText("Connecting to your radio");
    server.check = radioCheck("found", { ...known, ...check });
    await expect(heading(page)).toHaveText("Is this your radio?");
    await expect(heading(page)).toBeFocused();
    // A screen reader hears the change, also when the focus did not move.
    await expect(said(page)).toHaveText("Is this your radio? Harbor Light");
    expect(server.writes).toHaveLength(1);
    await button(page, "Connect Harbor Light").click();
    await expect(heading(page)).toHaveText("Connecting to Harbor Light");
  });

test("asks again after a reload, and when the connection was refused", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3")] },
  });
  await page.goto("/sources/add");
  await row(page, "Connect Heltec V3").click();
  await expect(heading(page)).toHaveText("Connecting to your radio");
  await page.reload();
  server.check = radioCheck("found", known);
  await expect(heading(page)).toHaveText("Is this your radio?");

  await page.goto("/sources/add");
  await row(page, "Connect Heltec V3").click();
  await expect(heading(page)).toHaveText("Connecting to your radio");
  server.lose = "/connection";
  server.check = radioCheck("found", known);
  await expect(heading(page)).toHaveText("Is this your radio?");
  await expect(button(page, "Connect Harbor Light")).toBeEnabled();
});

test("takes the token from the link of the installer, and then shows the radios", async ({
  page,
}) => {
  await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3")] },
  });
  const sent: unknown[] = [];
  let claimed = false;
  await page.route("**/api/v1/setup/status", (route) =>
    route.fulfill({ json: { claimed } }),
  );
  await page.route("**/api/v1/setup", async (route) => {
    const body = route.request().postDataJSON() as { setup_token: string };
    sent.push(body.setup_token);
    if (body.setup_token !== "made-up_Token")
      return route.fulfill({
        status: 401,
        json: {
          code: "invalid_setup_token",
          detail: "The setup token is incorrect.",
        },
      });
    claimed = true;
    const me = await page.request.get("/api/v1/auth/me");
    return route.fulfill({ json: await me.json() });
  });
  const token = page.getByLabel("Setup token");
  const create = button(page, "Create owner account");
  await page.goto("/#setup=wrong-token");
  await expect(create).toBeVisible();
  await expect(token).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  await page.getByLabel("Username", { exact: true }).fill("captain");
  await page.getByLabel("Password", { exact: true }).fill("a made-up password");
  await create.click();
  await expect(page.getByText("The setup token is incorrect.")).toBeVisible();
  await expect(token).toBeVisible();
  await expect(token).toHaveValue("");
  await expectAccessible(page);

  // The right link, opened in the same tab, does not reload the page.
  await page.evaluate(() => {
    location.hash = "#setup=made-up_Token";
  });
  await expect(token).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe("");
  await create.click();
  await expect(page).toHaveURL(/\/sources\/add$/);
  await expect(row(page, "Connect Heltec V3")).toBeVisible();
  expect(sent).toEqual(["wrong-token", "made-up_Token"]);
});

test("leaves a person where they went when a late answer comes", async ({
  page,
}) => {
  const { until, release } = held();
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3")] },
  });
  await page.goto("/sources/add");
  const others = button(page, "Connect something else");
  await expect(others).toBeVisible();
  server.hold = until;
  await row(page, "Connect Heltec V3").click();
  await expect.poll(() => server.writes).toHaveLength(1);
  await others.click();
  await row(page, "Bluetooth").click();
  await expect(page).toHaveURL(/\/bluetooth$/);
  const answer = page.waitForResponse("**/radio-setup/checks");
  release();
  await (await answer).finished();
  await expect(heading(page)).toHaveText("Which radio?");
  await expect(page).toHaveURL(/\/bluetooth$/);

  // The same step again is another visit.
  const second = held();
  server.hold = second.until;
  await row(page, "Heltec V3").click();
  await expect.poll(() => server.writes).toHaveLength(2);
  server.hold = null;
  await backLink(page).click();
  await others.click();
  await row(page, "Bluetooth").click();
  await expect(heading(page)).toHaveText("Which radio?");
  const late = page.waitForResponse("**/radio-setup/checks");
  second.release();
  await (await late).finished();
  await page.waitForTimeout(100);
  await expect(page).toHaveURL(/\/bluetooth$/);
});

test("leaves a person who gave up listening to an MQTT server", async ({
  page,
}) => {
  const { until, release } = held();
  const server = await serveSetup(page, { hold: until });
  await page.goto("/sources/add/internet");
  await page.getByLabel("State", { exact: true }).selectOption("Michigan");
  await button(page, "Start listening").click();
  await expect.poll(() => server.writes).toHaveLength(1);
  await backLink(page).click();
  await expect(page).toHaveURL(/\/sources\/add$/);
  const answer = page.waitForResponse("**/radio-setup/internet");
  release();
  await (await answer).finished();
  await page.waitForTimeout(100);
  await expect(page).toHaveURL(/\/sources\/add$/);
});

test("asks which radio when there are several, and never opens one that is in use", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    search: {
      state: "ready",
      radios: [
        foundRadio("ESP32 board", {
          endpoint: "/dev/serial/by-id/usb-one",
          port_name: "ttyACM0",
        }),
        foundRadio("ESP32 board", {
          endpoint: "/dev/serial/by-id/usb-two",
          serial_ending: "91A0",
          port_name: "ttyACM1",
        }),
        foundRadio("RAK4631", { source_name: "Otter Cove" }),
        foundRadio("T-Beam", { source_id: SOURCE, source_name: known.name }),
      ],
    },
  });
  await page.goto("/sources/add");
  // The one that is already connected cannot be picked.
  await expect(row(page, "Connect")).toHaveCount(3);
  await button(page, "Connect something else").click();
  await row(page, "USB cable").click();
  await expect(heading(page)).toHaveText("Which radio?");
  await expect(heading(page)).toBeFocused();
  // A radio that BunnyUI knows has the name that the person gave it.
  await expect(row(page, known.name)).toContainText(
    "Already connected, T-Beam",
  );
  await expect(row(page, "Otter Cove")).toContainText(
    "Connection turned off, RAK4631",
  );
  await expect(page.locator("#main")).toContainText(
    "Not sure which? Unplug one and look again.",
  );
  await expect(page.locator("#main button.link-row")).toHaveCount(3);
  await row(page, "T-Beam").click();
  expect(server.writes).toEqual([]);

  // The person unplugged one, so the names tell the others apart.
  server.search.radios.shift();
  await button(page, "Look again").click();
  await expect(row(page, "ESP32 board")).toContainText(
    "Port ttyACM1, serial ends in 91A0",
  );
  await expect(page.locator("#main")).not.toContainText("Not sure which?");
  await expect(heading(page)).toBeFocused();
  await tabTo(row(page, "ESP32 board"));
  await page.keyboard.press("Enter");
  await expect(heading(page)).toHaveText("Connecting to your radio");
  expect(server.writes).toMatchObject([
    { body: { endpoint: "/dev/serial/by-id/usb-two" } },
  ]);
});

for (const [state, title, action] of [
  ["ready", "No radio found over Bluetooth", true],
  ["unavailable", "The search did not work", true],
  ["not_set_up", "BunnyUI cannot look over Bluetooth", false],
] as const)
  test(`says what to do when the search answers ${state} without a radio`, async ({
    page,
  }) => {
    const server = await serveSetup(page, { search: { state, radios: [] } });
    await page.goto("/sources/add/bluetooth");
    await expect(heading(page)).toHaveText(title);
    await expect(button(page, "Look again")).toHaveCount(action ? 1 : 0);
    await openDetails(page.locator("#main details.advanced"));
    await page
      .getByLabel("Bluetooth address", { exact: true })
      .fill(bluetoothAddress.endpoint);
    await button(page, "Check this address").click();
    await expect(page).toHaveURL(new RegExp(`/${CHECK}$`));
    expect(server.writes[0]?.body).toEqual({
      transport: "ble",
      endpoint: bluetoothAddress.endpoint,
    });
  });

test("pairs over Bluetooth with the code that the radio shows", async ({
  page,
}) => {
  const server = await openCheck(
    page,
    radioCheck("opening", { address: bluetoothAddress }),
  );
  await expect(
    page.getByText("Bluetooth can take a few minutes the first time."),
  ).toBeVisible();
  server.check = radioCheck("code_needed", { address: bluetoothAddress });
  await expect(heading(page)).toHaveText("Enter the Bluetooth pairing code");
  const code = page.getByLabel("Bluetooth pairing code", { exact: true });
  await expect(code).toHaveAttribute("inputmode", "numeric");
  await expect(code).toBeFocused();
  await expect(code).toHaveAccessibleDescription(/6-digit code on its screen/);
  await code.fill("12");
  await page.keyboard.press("Enter");
  await expect(code).toHaveAccessibleDescription(/Enter the 6 digits/);
  await expect(code).toHaveAttribute("aria-invalid", "true");
  expect(server.writes).toEqual([]);
  // The next answer must not empty the field while a person types.
  await code.fill("012 3");
  await page.waitForResponse(`**/checks/${CHECK}`);
  await expect(code).toHaveValue("012 3");
  await code.fill("012 345");
  await button(page, "Pair with this radio").click();
  await expect(heading(page)).toHaveText("Connecting to your radio");
  await expect(heading(page)).toBeFocused();
  expect(server.writes).toMatchObject([
    { path: `checks/${CHECK}/code`, method: "PUT", body: { code: "012 345" } },
  ]);

  server.check = radioCheck("failed", {
    address: bluetoothAddress,
    code: "bluetooth_code_wrong",
  });
  await expect(heading(page)).toHaveText("That code did not match");
  await button(page, "Try again").click();
  await expect
    .poll(() => server.writes.at(-1)?.body)
    .toMatchObject({
      transport: "ble",
      endpoint: bluetoothAddress.endpoint,
    });
});

test("keeps the step through a reload, a lost connection, and Back", async ({
  page,
}) => {
  const server = await openCheck(page, radioCheck("reading"));
  await expect(heading(page)).toHaveText("Connecting to your radio");
  server.down = true;
  await expect(
    page.getByText("BunnyUI is not responding. This page keeps trying."),
  ).toBeVisible();
  server.down = false;
  server.check = radioCheck("found", known);
  await expect(heading(page)).toHaveText("Is this your radio?");
  await expect(page.getByText("BunnyUI is not responding")).toHaveCount(0);
  await page.reload();
  await expect(heading(page)).toHaveText("Is this your radio?");

  await backLink(page).click();
  await expect(heading(page)).toHaveText("What do you want to connect?");
  await page.goBack();
  await expect(heading(page)).toHaveText("Is this your radio?");
  await expect(button(page, "Connect Harbor Light")).toBeVisible();
  expect(server.writes).toEqual([]);

  await button(page, "Choose a different radio").click();
  await expect(page).toHaveURL(/\/sources\/add\/usb$/);
  server.check = null;
  await page.goBack();
  await expect(heading(page)).toHaveText("This attempt has ended");
  await button(page, "Look for a radio").click();
  await expect(page).toHaveURL(/\/sources\/add$/);
});

for (const [name, step, title, way, start] of [
  [
    "the search",
    "usb",
    "Which radio?",
    "Look again",
    { search: { state: "ready", radios: [foundRadio("A"), foundRadio("B")] } },
  ],
  [
    "the code",
    CHECK,
    "Enter the Bluetooth pairing code",
    "",
    { check: radioCheck("code_needed", { address: bluetoothAddress }) },
  ],
  [
    "a failure",
    CHECK,
    "The radio does not answer",
    "",
    { check: radioCheck("failed", { code: "radio_in_use" }) },
  ],
  [
    "the result",
    CHECK,
    "Harbor Light is connected",
    "",
    {
      check: radioCheck("connected", { ...known, source_id: SOURCE }),
      direct: "connected",
    },
  ],
  [
    "the internet",
    "internet",
    "Listen to the public MQTT server",
    "Try again",
    {},
  ],
] as [string, string, string, string, Partial<SetupServer>][])
  test(`comes back to ${name} after a reload, a lost connection, and Back`, async ({
    page,
  }) => {
    const server = await serveSetup(page, start);
    await page.goto("/sources/add");
    await page.goto(`/sources/add/${step}`);
    await expect(heading(page)).toHaveText(title);
    server.down = true;
    await page.reload();
    if (way) {
      await expect(button(page, way)).toBeVisible();
      server.down = false;
      await button(page, way).click();
    } else {
      await expect(
        page.getByText("BunnyUI is not responding. This page keeps trying."),
      ).toBeVisible();
      server.down = false;
    }
    await expect(heading(page)).toHaveText(title);
    await expect(page.getByText("BunnyUI is not responding")).toHaveCount(0);
    await backLink(page).click();
    await expect(heading(page)).toHaveText("What do you want to connect?");
    await page.goBack();
    await expect(heading(page)).toHaveText(title);
    expect(server.writes).toEqual([]);
  });

test("goes on after the answer to the code was lost, and keeps typed digits", async ({
  page,
}) => {
  const server = await openCheck(
    page,
    radioCheck("code_needed", { address: bluetoothAddress }),
  );
  const code = page.getByLabel("Bluetooth pairing code", { exact: true });
  await code.fill("012 345");
  server.down = true;
  await expect(page.getByText("BunnyUI is not responding")).toBeVisible();
  server.down = false;
  await expect(page.getByText("BunnyUI is not responding")).toHaveCount(0);
  await expect(code).toHaveValue("012 345");
  server.lose = "/code";
  await button(page, "Pair with this radio").click();
  // The server took the code, so the next look finds the step after it.
  await expect(heading(page)).toHaveText("Connecting to your radio");
  await expect(heading(page)).toBeFocused();
  expect(server.writes).toHaveLength(1);
});

test("keeps the same radio check after losing its first reply", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [foundRadio("Heltec V3")] },
    lose: "checks",
  });
  await page.goto("/sources/add/usb");
  const chosen = row(page, "Heltec V3");
  await chosen.click();
  await expect(page.locator("#main [role=alert]")).not.toBeEmpty();
  await chosen.click();
  await expect(page).toHaveURL(new RegExp(`/${CHECK}$`));
  expect(server.writes).toHaveLength(2);
  expect(server.writes[0]?.key).toBeTruthy();
  expect(server.writes[1]).toEqual(server.writes[0]);
});

test("reports the full radio count when the snapshot is a preview", async ({
  page,
}) => {
  await serveSetup(page, { direct: "connected" });
  await stopLiveUpdates(page);
  await page.route("**/api/v1/snapshot", (route) =>
    route.fulfill({
      json: {
        ...makeSnapshot([]),
        nodes: [{ id: "one", name: "Fictional radio" }],
        bounds: {
          total_nodes: 200,
          node_limit: 1,
          nodes_truncated: true,
          total_sources: 0,
          source_limit: 1,
          sources_truncated: false,
          total_links: 0,
          link_limit: 1,
          links_truncated: false,
        },
      },
    }),
  );
  await page.goto(`/sources/add/${SOURCE}`);
  await expect(page.locator(".connection-step")).toContainText(
    "BunnyUI knows about 200 radios.",
  );
});

test("connects one radio when the first answer was lost", async ({ page }) => {
  const server = await openCheck(page, radioCheck("found", known), {
    lose: "/connection",
  });
  const connect = button(page, "Connect Harbor Light");
  await connect.click();
  await expect(page.locator("#main [role=alert]")).not.toBeEmpty();
  await connect.click();
  await expect(heading(page)).toHaveText("Connecting to Harbor Light");
  const [first, second, ...more] = server.writes;
  expect(first?.path).toBe(`checks/${CHECK}/connection`);
  // The connection belongs to the check, so the same request cannot add another one.
  expect(second).toEqual(first);
  expect(more).toEqual([]);
});

test("watches one mesh when the first answer was lost", async ({ page }) => {
  const server = await serveSetup(page, { lose: "internet" });
  await page.goto("/sources/add/internet");
  await page.getByLabel("State", { exact: true }).selectOption("Michigan");
  await button(page, "Start listening").click();
  await expect(page.locator("#main [role=alert]")).not.toBeEmpty();
  await button(page, "Start listening").click();
  await expect(page).toHaveURL(new RegExp(`/sources/add/${SOURCE}$`));
  const [first, second, ...more] = server.writes;
  expect(first?.key).toBeTruthy();
  expect(second).toEqual(first);
  expect(more).toEqual([]);
});

test("says that another radio answered", async ({ page }) => {
  const server = await openCheck(
    page,
    radioCheck("connected", { ...known, source_id: SOURCE }),
    { direct: "disconnected", directCode: "radio_identity_mismatch" },
  );
  await expect(heading(page)).toHaveText("Another radio answered");
  await expect(heading(page)).toBeFocused();
  await expect(said(page)).toHaveText(
    "Another radio answered instead of Harbor Light.",
  );
  await expect(page.locator("#main")).toContainText(
    "It is not Harbor Light, so BunnyUI does not listen to it.",
  );
  await expectAccessible(page);
  await expect(
    page.getByRole("link", { name: "Open its settings" }),
  ).toHaveAttribute("href", `/sources/settings/${SOURCE}`);
  // Each new attempt has no reason at first. The statement stays, also after a long wait.
  await page.clock.install();
  await page.reload();
  await expect(heading(page)).toHaveText("Another radio answered");
  server.direct = "connecting";
  server.directCode = undefined;
  for (let wait = 0; wait < 4; wait++) {
    const answer = page.waitForResponse("**/api/v1/direct/sources");
    await page.clock.fastForward(30_000);
    await answer;
    await expect(heading(page)).toHaveText("Another radio answered");
  }
  await page.clock.resume();
  // The right radio can come back to its address.
  server.direct = "connected";
  await expect(heading(page)).toHaveText("Harbor Light is connected");
});

test("tells two radios apart whose addresses and ports look alike", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    search: {
      state: "ready",
      radios: [
        foundRadio("Attic", {
          transport: "tcp",
          endpoint: "192.168.1.1",
          port: 14403,
        }),
        foundRadio("Barn", {
          transport: "tcp",
          endpoint: "192.168.1.11",
          port: 4403,
        }),
      ],
    },
  });
  await page.goto("/sources/add/network");
  await expect(page.getByRole("list", { name: "Radios" })).toHaveText(
    /Attic.*Barn/s,
  );
  await row(page, "Barn").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toEqual({ transport: "tcp", endpoint: "192.168.1.11", port: 4403 });
});

test("stops when the person cancels, and offers the choice again", async ({
  page,
}) => {
  const server = await openCheck(page, radioCheck("reading"));
  await button(page, "Cancel").click();
  await expect(page).toHaveURL(/\/sources\/add\/usb$/);
  await expect(heading(page)).toBeFocused();
  expect(server.writes).toMatchObject([
    { method: "DELETE", path: `checks/${CHECK}` },
  ]);
});

test("keeps the pairing notice on screen after canceling a Bluetooth check", async ({
  page,
}) => {
  await openCheck(page, radioCheck("reading", { address: bluetoothAddress }));
  await page.route(`**/api/v1/radio-setup/checks/${CHECK}`, (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({
          json: radioCheck("canceled", { address: bluetoothAddress }),
        })
      : route.fallback(),
  );
  await button(page, "Cancel").click();
  await expect(page).toHaveURL(new RegExp(`/sources/add/${CHECK}$`));
  await expect(heading(page)).toHaveText("You stopped this attempt");
  await expect(heading(page)).toBeFocused();
  await expect(
    page.getByText(/The computer may stay paired with the radio/),
  ).toBeVisible();
  await button(page, "Choose a different radio").click();
  await expect(page).toHaveURL(/\/sources\/add\/bluetooth$/);
});

test("rejects an invalid Wi-Fi port before checking the address", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    search: { state: "ready", radios: [] },
  });
  await page.goto("/sources/add/network");
  await openAdvanced(page);
  const address = page.locator("#radio-address");
  await button(page, "Check this address").click();
  await expect(address).toHaveAccessibleDescription("Enter an address.");
  await expect(address).toHaveAttribute("aria-invalid", "true");
  await expect(address).toBeFocused();
  await address.fill("radio.example.invalid");
  await expect(address).not.toHaveAttribute("aria-invalid", /.*/);
  const port = page.getByLabel("Port", { exact: true });
  await port.fill("");
  await port.pressSequentially("abc");
  await button(page, "Check this address").click();
  await expect(port).toHaveAttribute("aria-invalid", "true");
  await expect(port).toHaveAccessibleDescription(
    "Enter a whole number from 1 to 65535.",
  );
  await expect(port).toBeFocused();
  expect(server.writes).toEqual([]);
  await port.fill("4403");
  await button(page, "Check this address").click();
  await expect.poll(() => server.writes[0]?.body).toMatchObject({ port: 4403 });
});

for (const [code, title] of [
  ["radio_in_use", "The radio does not answer"],
  ["radio_unavailable", "BunnyUI cannot find the radio"],
  ["radio_not_allowed", "BunnyUI is not allowed to use this radio"],
  ["unsupported_firmware", "This radio needs an update"],
  ["check_expired", "This attempt ended"],
] as const)
  test(`explains ${code} and offers a way on`, async ({ page }) => {
    await openCheck(page, radioCheck("failed", { code }));
    await expect(heading(page)).toHaveText(title);
    await expect(button(page, "Try again")).toBeVisible();
    await expect(button(page, "Choose a different radio")).toBeVisible();
    await openDetails(page.locator("#main details.advanced"));
    await expect(page.locator("#main dl")).toContainText("/dev/serial/by-id/");
  });

test("shows a radio that BunnyUI already uses as connected", async ({
  page,
}) => {
  await openCheck(
    page,
    radioCheck("failed", {
      code: "radio_already_connected",
      source_id: SOURCE,
    }),
  );
  await expect(heading(page)).toHaveText("This radio is already connected");
  await expect(button(page, "Try again")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "See my mesh" })).toBeVisible();
});

test("asks for the mesh only when there are several", async ({ page }) => {
  const server = await openCheck(page, radioCheck("found", known), {
    networks: [HOME, CABIN],
  });
  await page.getByLabel("Mesh group", { exact: true }).selectOption("Cabin");
  await openDetails(page.locator("#main details.advanced"));
  await page.getByLabel("Name in BunnyUI", { exact: true }).fill("Roof");
  await button(page, "Connect Harbor Light").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toEqual({
      name: "Roof",
      network_id: "cabin",
    });
});

test("keeps the mesh of a radio that returns", async ({ page }) => {
  const server = await openCheck(
    page,
    radioCheck("found", { ...known, network_id: "home" }),
    { networks: [CABIN, HOME] },
  );
  await expect(page.getByLabel("Mesh group", { exact: true })).toHaveValue(
    "home",
  );
  await button(page, "Connect Harbor Light").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toEqual({ name: "Harbor Light", network_id: "home" });
});

test("reads the meshes again when the first time failed", async ({ page }) => {
  const server = await serveSetup(page, {
    check: radioCheck("found", known),
    networks: [HOME, CABIN],
  });
  let failures = 1;
  await page.route("**/api/v1/networks", (route) =>
    failures-- > 0 ? route.abort("failed") : route.fallback(),
  );
  await page.goto(`/sources/add/${CHECK}`);
  await expect(page.getByRole("alert")).not.toBeEmpty();
  await button(page, "Connect Harbor Light").click();
  await expect(
    page.getByText("Choose its mesh group, then connect."),
  ).toBeVisible();
  expect(server.writes).toEqual([]);
  await page.getByLabel("Mesh group", { exact: true }).selectOption("Cabin");
  await button(page, "Connect Harbor Light").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toMatchObject({ network_id: "cabin" });
});

test("changes the answers only after it knows the earlier ones", async ({
  page,
}) => {
  const server = await serveSetup(page, {
    mqtt: "connected",
    networks: [CABIN, HOME],
    down: true,
  });
  await page.goto(`/sources/add/internet-${SOURCE}`);
  // Without the earlier connection, the same answers would add a second one.
  await expect(button(page, "Try again")).toBeVisible();
  await expect(button(page, "Start listening")).toHaveCount(0);
  server.down = false;
  await button(page, "Try again").focus();
  await page.keyboard.press("Enter");
  await expect(heading(page)).toBeFocused();
  const mesh = page.getByLabel("Mesh group", { exact: true });
  await expect(mesh).toHaveValue("home");
  await mesh.selectOption("Cabin");
  await button(page, "Start listening").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toMatchObject({
      network_id: "cabin",
      replaces: { source_id: SOURCE, revision: 3 },
    });
  expect(server.writes).toHaveLength(1);
});

test("leaves an area of only spaces to the server, and never watches the whole region instead", async ({
  page,
}) => {
  const server = await serveSetup(page);
  await page.goto("/sources/add/internet");
  await page
    .getByLabel("State", { exact: true })
    .selectOption("Another area, or a part of Canada");
  await page.getByLabel("Area", { exact: true }).fill("  ");
  await button(page, "Start listening").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toMatchObject({ region: "US", area: "  " });
});

test("opens the settings of a custom MQTT server instead of the public one", async ({
  page,
}) => {
  await serveSetup(page, {
    mqtt: "connected",
    hostname: "broker.example.invalid",
  });
  await page.goto(`/sources/add/internet-${SOURCE}`);
  await expect(page).toHaveURL(new RegExp(`/sources/settings/${SOURCE}$`));
});

test("listens to the public MQTT server, and changes the answers later", async ({
  page,
}) => {
  const server = await serveSetup(page);
  await page.goto("/sources/add");
  await row(page, "Public MQTT server").click();
  await expect(heading(page)).toHaveText("Listen to the public MQTT server");
  const region = page.getByLabel("Region", { exact: true });
  const state = page.getByLabel("State", { exact: true });
  const area = page.getByLabel("Area", { exact: true });
  await expect(region).toHaveValue("US");
  await expectAccessible(page);
  // The whole region is far too much, so nothing starts without an answer.
  await expect(area).toHaveCount(0);
  await button(page, "Start listening").click();
  await expect(state).toBeFocused();
  await expect(state).toHaveAccessibleDescription(/Choose a state or area\./);
  expect(server.writes).toEqual([]);
  await state.selectOption("Another area, or a part of Canada");
  await button(page, "Start listening").click();
  await expect(area).toBeFocused();
  await expect(area).toHaveAccessibleDescription(
    /Enter the area to listen to\./,
  );
  expect(server.writes).toEqual([]);
  await area.fill("bayarea");
  await expect(state).toHaveValue("other");
  await region.selectOption("Europe, 868 MHz");
  await expect(state).toHaveCount(0);
  await expect(area).toHaveValue("");
  await button(page, "Start listening").click();
  await expect(page).toHaveURL(new RegExp(`/sources/add/${SOURCE}$`));
  expect(server.writes).toMatchObject([
    { path: "internet", body: { region: "EU_868" } },
  ]);
  expect(server.writes[0]?.body).not.toHaveProperty("server");
  expect(server.writes[0]?.body).not.toHaveProperty("area");
  expect(server.writes[0]?.key).toBeTruthy();
  await expect(heading(page)).toHaveText("Connecting to Mesh in Europe");
  await expect(page.locator("#main")).toContainText(
    "This server passes on what radios report to it over MQTT.",
  );
  await expect(page.locator("#main")).not.toContainText("your radio");
  await expect(page.getByRole("link", { name: "See my mesh" })).toBeVisible();
  // The server sends what it stored at once, and BunnyUI skips a part of that.
  server.mqtt = "limited";
  await expect(heading(page)).toHaveText("Mesh in Europe is connected");
  await expect(page.locator("#main")).toContainText(
    "BunnyUI only listens here.",
  );

  await page.goto(`/sources/add/internet-${SOURCE}`);
  await expect(region).toHaveValue("EU_868");
  await area.fill("DE");
  await button(page, "Start listening").click();
  await expect
    .poll(() => server.writes[1]?.body)
    .toEqual({
      region: "EU_868",
      area: "DE",
      replaces: { source_id: SOURCE, revision: 3 },
    });
  await expect(page).toHaveURL(new RegExp(`/sources/add/${SOURCE}$`));
});

test("says that a connection was turned off instead of waiting for it", async ({
  page,
}) => {
  await serveSetup(page, { direct: "disabled" });
  await page.goto(`/sources/add/${SOURCE}`);
  await expect(heading(page)).toHaveText("Harbor Light is turned off");
  await expect(
    page.getByRole("link", { name: "Open its settings" }),
  ).toHaveAttribute("href", `/sources/settings/${SOURCE}`);
  await expectAccessible(page);
});

test("lists every connection in plain words, and opens its settings", async ({
  page,
}) => {
  await serve(page, { nodes: [own, radio("creek", "Creek", null)] });
  await serveSetup(page, { direct: "connected" });
  await openConnections(page);
  const list = page.getByRole("list", { name: "Connections", exact: true });
  await expect(list).toContainText("Harbor Light");
  await expect(list).toContainText("On USB, connected");
  await row(page, "Harbor Light").click();
  await expect(page).toHaveURL(new RegExp(`/sources/settings/${SOURCE}$`));
  await expect(heading(page)).toBeFocused();
  await backLink(page).click();
  await expect(heading(page)).toHaveText("Connections");
  await openAdvanced(page);
  await row(page, "Set up by hand").click();
  await expect(
    page
      .getByRole("list", { name: "Ways to set up by hand", exact: true })
      .getByRole("link"),
  ).toHaveText([
    /^Meshtastic radio/,
    /^MeshCore radio/,
    /^Custom MQTT server/,
    /^Channel passwords/,
  ]);
});

async function openConnections(page: Page): Promise<void> {
  await page.goto("/settings");
  await openSettings(page, "Connections");
}

test("lets only an administrator add a connection", async ({ page }) => {
  await withPermissions(page, ["observe:read"]);
  await stopLiveUpdates(page);
  const firstSnapshot = held();
  await page.route("**/api/v1/snapshot", async (route) => {
    await firstSnapshot.until;
    await route.continue();
  });
  const server = await serveSetup(page);
  const searches: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/.*(radio-setup|(direct|mqtt)\/sources)/.test(request.url()))
      searches.push(request.url());
  });
  try {
    await page.goto("/sources");
    await expect(page.getByText("Loading connections…")).toBeVisible();
    await expect(page.getByText("Nothing is connected yet.")).toHaveCount(0);
  } finally {
    firstSnapshot.release();
  }
  await expect(
    page.getByRole("link", { name: "Add a connection" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("list", { name: "Connections", exact: true }),
  ).toContainText("Fixture Meshtastic");
  await page.goto(`/sources/add/${CHECK}`);
  await expect(page.locator("#main")).toContainText(
    "Only an administrator can add a connection.",
  );
  expect(searches).toEqual([]);
  expect(server.writes).toEqual([]);
});

test("updates administrator connections when another browser adds or removes a radio", async ({
  page,
}) => {
  const server = await serveSetup(page, { direct: null });
  const mesh = await serve(page, {}, "none");
  await page.goto("/sources");
  await expect(page.getByText("Nothing is connected yet.")).toBeVisible();
  server.direct = "connected";
  await change(page, mesh, { source: "connected" });
  const saved = row(page, "Harbor Light");
  await expect(saved).toBeVisible();
  server.direct = null;
  await change(page, mesh, { source: "none" });
  await expect(saved).toHaveCount(0);
});

test("hides saved connections after access is lost and reloads them when access returns", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const permissions = ["admin", "observe:read"];
  await withPermissions(page, permissions);
  await page.route("**/api/v1/direct/sources", (route) =>
    route.fulfill({
      json: [
        {
          id: "saved-only",
          settings: {
            name: "Fictional saved radio",
            enabled: false,
            transport: "serial",
          },
        },
      ],
    }),
  );
  await page.goto("/sources");
  const list = page.getByRole("list", { name: "Connections", exact: true });
  await expect(list).toContainText("Fictional saved radio");
  await expect(page.getByText("Advanced: set up by hand")).toBeVisible();

  permissions.shift();
  await refreshObservations(page);
  await expect(list).not.toContainText("Fictional saved radio");
  await expect(page.getByText("Advanced: set up by hand")).toHaveCount(0);

  permissions.push("admin");
  await refreshObservations(page);
  await expect(list).toContainText("Fictional saved radio");
});

test("asks the real server, which has no search in this installation", async ({
  page,
}) => {
  await page.goto("/sources/add/usb");
  await expect(heading(page)).toHaveText("BunnyUI cannot look on USB");
  await page.goto("/sources/add/check-that-never-existed");
  await expect(heading(page)).toHaveText("This attempt has ended");
  await expect(said(page)).toHaveText("This attempt has ended");
});

const steps: [string, string, Partial<SetupServer>][] = [
  [
    "the radios nearby",
    "",
    { search: { state: "ready", radios: [foundRadio("A"), wifi] } },
  ],
  ["the ways", "", {}],
  [
    "the radios",
    "usb",
    { search: { state: "ready", radios: [foundRadio("A"), foundRadio("B")] } },
  ],
  ["no radio", "network", {}],
  ["the wait", CHECK, { check: radioCheck("reading") }],
  [
    "the code",
    CHECK,
    { check: radioCheck("code_needed", { address: bluetoothAddress }) },
  ],
  ["the radio", CHECK, { check: radioCheck("found", known) }],
  [
    "a failure",
    CHECK,
    { check: radioCheck("failed", { code: "radio_in_use" }) },
  ],
  [
    "the result",
    CHECK,
    {
      check: radioCheck("connected", { ...known, source_id: SOURCE }),
      direct: "connected",
    },
  ],
  ["the internet", "internet", {}],
];
for (const [name, step, start] of steps)
  test(`keeps ${name} short, usable, and inside every window`, async ({
    page,
  }) => {
    test.setTimeout(60_000);
    await serveSetup(page, start);
    await page.goto(`/sources/add${step && `/${step}`}`);
    await expect(heading(page)).toBeVisible();
    await expect(page.locator("#main")).not.toContainText("Loading");
    await expect(page.locator("#main")).not.toContainText("Looking for");
    for (const [width, height] of [
      [1280, 800],
      [844, 390],
      [390, 780],
      [320, 640],
    ] as const) {
      await page.setViewportSize({ width, height });
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        await expectAccessible(page);
      }
    }
    // A narrow window adds the handle of its sheet.
    await page.setViewportSize({ width: 1280, height: 800 });
    await expectSimple(page, { words: 50, controls: 5 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    expect(
      await page.evaluate(() =>
        document
          .getAnimations()
          .filter(({ playState }) => playState === "running")
          .map(({ effect }) => String((effect as KeyframeEffect).target)),
      ),
    ).toEqual([]);
    await expectLargeText(page);
  });

test("watches one state, and shows it again later", async ({ page }) => {
  const server = await serveSetup(page, {
    topics: ["msh/US/MI/2/e/LongFast/#", "msh/US/MI/+/2/e/LongFast/#"],
    mqtt: "connected",
  });
  await page.goto(`/sources/add/internet-${SOURCE}`);
  const state = page.getByLabel("State", { exact: true });
  await expect(state).toHaveValue("MI");
  await button(page, "Start listening").click();
  await expect
    .poll(() => server.writes[0]?.body)
    .toMatchObject({ region: "US", area: "MI" });
});
