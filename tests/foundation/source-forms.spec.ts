import { type APIRequestContext, expect, test } from "@playwright/test";
import type { SourceCheck } from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  fixtureMetadata,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import { expectAccessible, expectReflow } from "./page-checks";
import { problem } from "./rules-mock";
import {
  alert,
  button,
  CORE_MESH,
  companion,
  field,
  freeRadio,
  HOME,
  heading,
  MESH,
  openSource,
  PUBLIC_KEY,
  radio,
  SourceService,
  server,
} from "./sources-mock";
import { openAdvanced } from "./workspace-controls";

const UNSURE = "BunnyUI could not confirm that this was saved.";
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

test("explains each wrong answer beside its field, and opens the section that hides one", async ({
  page,
}) => {
  const service = new SourceService();
  await service.install(page);
  await page.goto(`${HOME}/new-radio`);
  await expect(heading(page)).toHaveText("New Meshtastic radio");
  await expectAccessible(page);
  await button(page, "Save").click();
  await expect(field(page, "Name")).toBeFocused();
  for (const [name, text] of [
    ["Name", "Enter a name."],
    ["Address", /Enter the address of the radio\.$/],
    ["Radio ID", /Enter ! and eight characters/],
  ] as const) {
    await expect(field(page, name)).toHaveAttribute("aria-invalid", "true");
    await expect(field(page, name)).toHaveAccessibleDescription(text);
  }
  await field(page, "Name").fill("Fictional ridge");
  await field(page, "Address").fill("ridge.example.invalid");
  await field(page, "Radio ID").fill("ridge");
  await button(page, "Save").click();
  await expect(field(page, "Radio ID")).toBeFocused();
  await field(page, "Radio ID").fill(" !1234ABCD ");

  // A wrong value in the closed section opens it.
  const advanced = await openAdvanced(page);
  await field(page, "Longest wait for one request, in seconds").fill("30");
  await field(page, "Longest wait for the radio to answer, in seconds").fill(
    "15",
  );
  await advanced.locator("> summary").click();
  await expect(advanced).not.toHaveAttribute("open", "");
  await button(page, "Save").click();
  await expect(advanced).toHaveAttribute("open", "");
  const contact = field(
    page,
    "Longest wait for the radio to answer, in seconds",
  );
  await expect(contact).toBeFocused();
  await expect(contact).toHaveAccessibleDescription(
    /at least as long for the radio/,
  );
  await field(page, "Longest wait for one request, in seconds").fill("1");
  await button(page, "Save").click();
  await expect(
    field(page, "Longest wait for one request, in seconds"),
  ).toHaveAccessibleDescription(/from 2 to 60/);
  await field(page, "Longest wait for one request, in seconds").fill("15");
  expect(service.writes).toEqual([]);

  // The port belongs to a network connection only.
  await field(page, "Port").fill("0");
  await page.getByRole("radio", { name: "Bluetooth", exact: true }).check();
  await field(page, "Bluetooth address").fill("AA:BB:CC:DD:EE:FF");
  await button(page, "Save").click();
  await expect(page).toHaveURL(new RegExp(`${HOME}/made-connection$`));
  await expect(
    page.getByText("Saved. Turn it on when you are ready.", { exact: true }),
  ).toBeVisible();
  expect(service.writes).toMatchObject([
    {
      method: "POST",
      path: "/direct/sources",
      body: {
        name: "Fictional ridge",
        network_id: MESH.id,
        transport: "ble",
        endpoint: "AA:BB:CC:DD:EE:FF",
        expected_node_id: "!1234abcd",
        port: 4403,
        enabled: false,
      },
    },
  ]);
});

test("asks for a whole MeshCore key, and offers a repeater only what it has", async ({
  page,
}) => {
  const service = new SourceService();
  await service.install(page);
  await page.goto(`${HOME}/new-meshcore`);
  await field(page, "Name").fill("Fictional repeater");
  await page.getByRole("radio", { name: "Bluetooth", exact: true }).check();
  await page
    .getByRole("radio", { name: "Repeater, status only", exact: true })
    .check();
  await expect(
    page.getByRole("radio", { name: "Bluetooth", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("radio", { name: "USB cable", exact: true }),
  ).toBeChecked();
  await field(page, "USB port").fill("/dev/fictional-repeater");
  const key = field(page, "Public key");
  for (const wrong of ["!1234abcd", PUBLIC_KEY.slice(1), `${PUBLIC_KEY}a1`]) {
    await key.fill(wrong);
    await button(page, "Save").click();
    await expect(key).toBeFocused();
    await expect(key).toHaveAccessibleDescription(/64 characters/);
  }
  expect(service.writes).toEqual([]);
  await key.fill(PUBLIC_KEY);
  await openAdvanced(page);
  // A mesh of the other kind cannot hold this radio.
  await expect(field(page, "Mesh group").locator("option")).toHaveText([
    CORE_MESH.name,
    "A new group",
  ]);
  await field(page, "Mesh group").selectOption({
    label: "A new group",
  });
  await field(page, "Name of the new mesh group").fill("Second MeshCore mesh");
  await page.setViewportSize({ width: 320, height: 800 });
  await expectAccessible(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });
  await expectReflow(page);
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText("Fictional repeater");
  expect(service.writes).toMatchObject([
    {
      path: "/networks",
      body: { name: "Second MeshCore mesh", protocol: "meshcore" },
    },
    {
      path: "/meshcore/sources",
      body: {
        source_type: "repeater_status",
        transport: "serial",
        expected_public_key: PUBLIC_KEY,
        network_id: "made-mesh",
        enabled: false,
      },
    },
  ]);
});

test("asks whether the radio is free before it connects to another address", async ({
  page,
}) => {
  const service = new SourceService();
  service.direct = [radio({ enabled: true })];
  await service.install(page);
  await openSource(page, service.direct[0] as (typeof service.direct)[0], true);
  // Another name needs no new connection.
  await field(page, "Name").fill("Renamed radio");
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText("Renamed radio");
  await expect(page.getByText("Saved.", { exact: true })).toBeVisible();
  expect(service.writes).toHaveLength(1);

  await button(page, "Change settings").click();
  await field(page, "Address").fill("other.example.invalid");
  await button(page, "Save").click();
  const dialog = freeRadio(page);
  await expect(dialog).toContainText("one app at a time");
  await expect(dialog).toContainText("not encrypted");
  await expectAccessible(page, "dialog[open]");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(field(page, "Address")).toHaveValue("other.example.invalid");
  expect(service.writes).toHaveLength(1);
  await button(page, "Save").click();
  await dialog
    .getByRole("button", { name: "Save and connect", exact: true })
    .click();
  await expect(heading(page)).toHaveText("Renamed radio");
  await expect(heading(page)).toBeFocused();
  expect(service.writes[1]?.body).toMatchObject({
    endpoint: "other.example.invalid",
    enabled: true,
    revision: 4,
  });
});

test("turns a radio on only after the question, and off at once", async ({
  page,
}) => {
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  await openSource(page, companion());
  const listen = page.getByRole("switch", { name: "Use this radio" });
  const state = page.getByTestId("source-state");
  await expect(state).toContainText("Turned off");
  await listen.click();
  await freeRadio(page)
    .getByRole("button", { name: "Cancel", exact: true })
    .click();
  await expect(listen).not.toBeChecked();
  expect(service.writes).toEqual([]);

  await listen.click();
  // The answer to the first request gets lost, so the second one repeats it.
  service.onwrite = async (route) => {
    if (service.writes.length > 1) return false;
    await route.abort("failed");
    return true;
  };
  await freeRadio(page)
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  await expect(alert(page)).toHaveText(
    "BunnyUI could not confirm the change. Try the switch again.",
  );
  await expect(listen).not.toBeChecked();
  await listen.click();
  await freeRadio(page)
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  await expect(listen).toBeChecked();
  await expect(page.getByText("Turned on.", { exact: true })).toBeVisible();
  await expect(state).toContainText("Connected");
  expect(service.writes[1]).toEqual(service.writes[0]);

  await listen.click();
  await expect(listen).not.toBeChecked();
  await expect(
    page.getByText("Turned off. BunnyUI keeps what it already heard.", {
      exact: true,
    }),
  ).toBeVisible();
  expect(service.writes[2]?.body).toMatchObject({ enabled: false });
  expect(service.writes[2]?.key).not.toBe(service.writes[1]?.key);

  service.onwrite = async (route) => {
    await problem(route, 409, "radio_ownership_conflict", "In use.");
    return true;
  };
  await listen.click();
  await freeRadio(page)
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  await expect(alert(page)).toHaveText(
    "Another connection already uses this radio. Turn that one off first.",
  );
  await expect(listen).not.toBeChecked();
  await expectAccessible(page);
});

test("locks an uncertain save until the same request gets an answer, and shows a conflict", async ({
  page,
}) => {
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  await openSource(page, companion(), true);
  const answers = [
    (route) => route.abort("failed"),
    (route) => problem(route, 503, "service_unavailable", "Not now."),
    // A refusal does not prove that the first request never arrived.
    (route) => problem(route, 403, "origin_denied", "Not from here."),
    (route) => problem(route, 409, "revision_conflict", "Changed."),
  ] satisfies ((route: Parameters<typeof problem>[0]) => Promise<void>)[];
  service.onwrite = async (route) => {
    await answers[service.writes.length - 1]?.(route);
    return true;
  };
  await field(page, "Public key").fill("b2".repeat(32));
  await button(page, "Save").click();
  const again = button(page, "Save again");
  for (let sent = 1; sent < 4; sent += 1) {
    await expect.poll(() => service.writes.length).toBe(sent);
    await expect(alert(page)).toContainText(UNSURE);
    await expect(field(page, "Name")).toBeDisabled();
    await expect(field(page, "Public key")).toBeDisabled();
    await expect(again).toBeEnabled();
    // A change that a script makes does not reach the request.
    await field(page, "Name").evaluate((input: HTMLInputElement) => {
      input.value = "Changed while locked";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await again.click();
  }
  await expect(alert(page)).toContainText("Someone else changed this");
  expect(service.writes).toHaveLength(4);
  expect(service.writes[0]?.key).toMatch(/^[0-9a-f-]{36}$/);
  for (const write of service.writes) expect(write).toEqual(service.writes[0]);
  expect(service.writes[0]?.body).toMatchObject({
    name: "Fictional companion",
    revision: 3,
    expected_public_key: "b2".repeat(32),
  });
  await expect(button(page, "Save")).toHaveCount(0);

  service.meshcore = [companion({ name: "Changed by someone else" })];
  await button(page, "Show the current settings").click();
  await expect(heading(page)).toHaveText("Changed by someone else");
  await expect(heading(page)).toBeFocused();
});

for (const [path, answers] of [
  ["new-radio", { Address: "ridge.example.invalid", "Radio ID": "!1234abcd" }],
  ["new-server", { Server: "mqtt.example.invalid" }],
  [
    "new-meshcore",
    { Address: "ridge.example.invalid", "Public key": PUBLIC_KEY },
  ],
] as const)
  test(`has Save after the advanced section, and locks it during a save (${path})`, async ({
    page,
  }) => {
    const service = new SourceService();
    await service.install(page);
    await page.goto(`${HOME}/${path}`);
    await field(page, "Name").fill("Fictional ridge");
    for (const [name, value] of Object.entries(answers))
      await field(page, name).fill(value);
    const advanced = await openAdvanced(page);
    expect(
      await advanced.evaluate((section) => {
        const save = section
          .closest("form")
          ?.querySelector("button[type=submit]");
        return Boolean(
          save &&
            save.compareDocumentPosition(section) &
              Node.DOCUMENT_POSITION_PRECEDING,
        );
      }),
    ).toBe(true);
    const port = advanced.getByLabel("Port", { exact: true });
    await expect(port).toBeEnabled();

    let release = (): void => {};
    const released = new Promise<void>((resolve) => {
      release = resolve;
    });
    service.onwrite = async () => {
      await released;
      return false;
    };
    await button(page, "Save").click();
    await expect.poll(() => service.writes.length).toBe(1);
    await expect(advanced).toHaveAttribute("open", "");
    await expect(port).toBeVisible();
    await expect(port).toBeDisabled();
    await expect(field(page, "Name")).toBeDisabled();
    release();
    await expect(heading(page)).toHaveText("Fictional ridge");
    expect(service.writes).toHaveLength(1);
  });

test("keeps a port that somebody chose when the encryption changes and changes back", async ({
  page,
}) => {
  const service = new SourceService();
  // This server uses encryption on the port that is usual without it.
  const unusual = server({ port: 1883 });
  service.servers = [unusual];
  await service.install(page);
  await openSource(page, unusual, true);
  await openAdvanced(page);
  const port = field(page, "Port");
  const encrypted = field(page, "Encrypt the connection");
  await expect(encrypted).toBeChecked();
  await expect(port).toHaveValue("1883");
  await encrypted.uncheck();
  await expect(port).toHaveValue("1883");
  await encrypted.check();
  await expect(port).toHaveAccessibleDescription("Usually 8883.");
  await expect(port).toHaveValue("1883");

  // Nobody chose the port of a new server, so it follows the encryption.
  await page.goto(`${HOME}/new-server`);
  await openAdvanced(page);
  await expect(encrypted).toBeChecked();
  await expect(port).toHaveValue("8883");
  await encrypted.uncheck();
  await expect(port).toHaveValue("1883");
  await encrypted.check();
  await expect(port).toHaveValue("8883");
});

test("asks for the sign-in again when a server moves, and never keeps a password on the page", async ({
  page,
}) => {
  const service = new SourceService();
  service.servers = [server()];
  await service.install(page);
  await openSource(page, server(), true);
  service.onwrite = async (route) => {
    if (service.writes.length > 1) return false;
    await problem(route, 409, "secret_reentry_required", "Enter it again.");
    return true;
  };
  await field(page, "Server").fill("moved.example.invalid");
  await button(page, "Save").click();
  const username = field(page, "Username");
  await expect(username).toBeFocused();
  await expect(username).toHaveAccessibleDescription(
    /does not send the saved ones to another address/,
  );
  await expect(button(page, "Save")).toBeEnabled();
  await username.fill("fictional-user");
  await field(page, "Password").fill("fictional-password");

  // Each topic stands once, on its own line.
  await field(page, "Topics").fill("msh/US/2/e/#\nmsh/US/2/e/#");
  await button(page, "Save").click();
  const topics = field(page, "Topics");
  await expect(topics).toBeFocused();
  await expect(topics).toHaveAttribute("aria-invalid", "true");
  await expect(topics).toHaveAccessibleDescription(/only once/);
  await topics.fill("msh/US/2/e/#\n\nmsh/US/2/json/#");
  const encrypted = field(page, "Encrypt the connection");
  await encrypted.uncheck();
  await expect(page.locator("#main")).toContainText(
    "Anyone along the way can read the password and every report.",
  );
  await expect(field(page, "Port")).toHaveValue("1883");
  await expect(field(page, "Port")).toHaveAccessibleDescription(
    "Usually 1883.",
  );
  await encrypted.check();
  await expect(field(page, "Port")).toHaveValue("8883");
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText("Fictional server");
  expect(service.writes[0]?.body).not.toHaveProperty("credentials");
  expect(service.writes[1]?.body).toMatchObject({
    hostname: "moved.example.invalid",
    port: 8883,
    tls: true,
    allow_insecure: false,
    topics: ["msh/US/2/e/#", "msh/US/2/json/#"],
    credentials: {
      username: "fictional-user",
      password: "fictional-password",
    },
  });
  await button(page, "Change settings").click();
  await openAdvanced(page);
  await expect(username).toHaveValue("");
  await expect(field(page, "Password")).toHaveValue("");
});

test("keeps the usual port of a server beside its encryption, and one that a person typed", async ({
  page,
}) => {
  const service = new SourceService();
  await service.install(page);
  await page.goto(`${HOME}/new-server`);
  await field(page, "Name").fill("Fictional server");
  await field(page, "Server").fill("mqtt.example.invalid");
  await field(page, "Topics").fill("msh/US/2/e/LongFast/#");
  await openAdvanced(page);
  const port = field(page, "Port");
  const encrypted = field(page, "Encrypt the connection");
  await expect(port).toHaveValue("8883");
  await encrypted.uncheck();
  await expect(port).toHaveValue("1883");
  await expect(
    page.getByText("Anyone along the way can read the password"),
  ).toBeVisible();
  await port.fill("8883");
  await encrypted.check();
  await encrypted.uncheck();
  await expect(port).toHaveValue("8883");
  await port.fill("70000");
  await button(page, "Save").click();
  await expect(port).toBeFocused();
  await expect(port).toHaveAccessibleDescription(/from 1 to 65535/);
  expect(service.writes).toEqual([]);
});

test("does not lose a sign-in when the server refuses something else", async ({
  page,
}) => {
  const service = new SourceService();
  await service.install(page);
  await page.goto(`${HOME}/new-server`);
  service.onwrite = async (route) => {
    if (service.writes.length > 1) return false;
    await problem(route, 422, "invalid_mqtt_topics", "Wrong topics.");
    return true;
  };
  await field(page, "Name").fill("Fictional server");
  await field(page, "Server").fill("mqtt.example.invalid");
  await openAdvanced(page);
  const username = field(page, "Username");
  await username.fill("fictional-user");
  await field(page, "Password").fill("fictional-password");
  await button(page, "Save").click();
  await expect(field(page, "Topics")).toBeFocused();
  await expect(username).toHaveValue("");
  await expect(field(page, "Password")).toHaveValue("");

  // The next save waits for the sign-in, or for the answer that there is none.
  await field(page, "Topics").fill("msh/US/2/json/#");
  await button(page, "Save").click();
  await expect(username).toBeFocused();
  await expect(username).toHaveAccessibleDescription(
    /Enter the username and the password again/,
  );
  await expectAccessible(page);
  expect(service.writes).toHaveLength(1);
  await field(page, "Save without a sign-in").check();
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText("Fictional server");
  expect(service.writes[0]?.body).toHaveProperty("credentials");
  expect(service.writes[1]?.body).not.toHaveProperty("credentials");
});

test("says that a new connection is saved while the list still loads", async ({
  page,
}) => {
  const service = new SourceService();
  await service.install(page);
  await page.goto(`${HOME}/new-radio`);
  await field(page, "Name").fill("Fictional ridge");
  await field(page, "Address").fill("ridge.example.invalid");
  await field(page, "Radio ID").fill("!1234abcd");
  let release = (): void => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  service.onread = async () => {
    if (service.writes.length) await released;
    return false;
  };
  await button(page, "Save").click();
  await expect(
    page.getByText("Saved. Loading…", { exact: true }),
  ).toBeVisible();
  await expect(page.locator("#main")).not.toContainText("does not exist");
  await expect(heading(page)).toBeFocused();
  release();
  await expect(heading(page)).toHaveText("Fictional ridge");
  await expect(heading(page)).toBeFocused();
});

test("does not ask to repeat a change that arrived after all", async ({
  page,
}) => {
  const service = new SourceService();
  service.meshcore = [companion()];
  await service.install(page);
  await openSource(page, companion());
  service.onwrite = async (route) => {
    // The server stores the change, and its answer gets lost.
    service.meshcore = [{ ...companion({ enabled: true }), revision: 4 }];
    await route.abort("failed");
    return true;
  };
  const listen = page.getByRole("switch", { name: "Use this radio" });
  await listen.click();
  await freeRadio(page)
    .getByRole("button", { name: "Turn on", exact: true })
    .click();
  await expect(listen).toBeChecked();
  await expect(page.getByText("Turned on.", { exact: true })).toBeVisible();
  await expect(alert(page)).toHaveCount(0);
});

test("keeps the answers through an expired session", async ({ page }) => {
  await allowReauthentication(page);
  const service = new SourceService();
  service.networks = [];
  await service.install(page);
  await page.goto(`${HOME}/new-meshcore`);
  await field(page, "Name").fill("Fictional draft");
  await field(page, "Address").fill("draft.example.invalid");
  await field(page, "Public key").fill(PUBLIC_KEY);
  service.onwrite = async (route) => {
    if (service.writes.length > 1) return false;
    await problem(route, 401, "authentication_required", "Sign in.");
    return true;
  };
  await button(page, "Save").click();
  await reauthenticate(page);
  await expect(field(page, "Name")).toHaveValue("Fictional draft");
  await expect(field(page, "Address")).toHaveValue("draft.example.invalid");
  await button(page, "Save").click();
  await expect(heading(page)).toHaveText("Fictional draft");
  // Without a mesh, the form makes the first one.
  expect(service.writes.map(({ path }) => path)).toEqual([
    "/networks",
    "/networks",
    "/meshcore/sources",
  ]);
  expect(service.writes[1]?.key).toBe(service.writes[0]?.key);
  expect(service.writes[2]?.body).toMatchObject({ network_id: "made-mesh" });
});

test("repeats a lost request to test a server or to watch a radio, and drops a result after a change", async ({
  page,
}) => {
  const service = new SourceService();
  service.servers = [server()];
  await service.install(page);
  let state: SourceCheck["state"] = "queued";
  const result = (): SourceCheck => ({
    id: "check-1",
    source_id: "fictional-server",
    revision: service.servers[0]?.revision ?? 0,
    state,
    code: state === "failed" ? "connection_refused" : null,
  });
  const lost = new Set<string>();
  service.onwrite = async (route, { path, body }) => {
    if (path.endsWith("fictional-server")) return false;
    if (!lost.has(path)) {
      lost.add(path);
      await route.abort("failed");
    } else
      await route.fulfill({
        status: 202,
        json: path.endsWith("/checks")
          ? result()
          : {
              node_id: "node-1",
              native_id: body.native_id,
              network_id: MESH.id,
              source_id: "fictional-server",
              watched: true,
            },
      });
    return true;
  };
  service.onread = async (route, path) => {
    if (!path.includes("/checks/")) return false;
    await route.fulfill({ json: result() });
    return true;
  };
  const keysOf = (end: string) =>
    service.writes
      .filter(({ path }) => path.endsWith(end))
      .map(({ key }) => key);

  await openSource(page, server());
  const advanced = await openAdvanced(page);
  const test = button(page, "Test the connection");
  await test.click();
  await expect(alert(page)).toHaveText(/\S/);
  await test.click();
  await expect(advanced).toContainText("The test is waiting for its turn.");
  state = "failed";
  await expect(advanced).toContainText(
    "The test failed. Check the server, the sign-in, the topics, and the encryption. Reason: Connection refused.",
  );
  const [first, second] = keysOf("/checks");
  expect(second).toBe(first);
  state = "succeeded";
  await test.click();
  await expect(advanced).toContainText("This says nothing about a radio.");
  expect(keysOf("/checks")[2]).not.toBe(first);

  const watched = field(page, "Radio ID");
  await watched.fill("nobody");
  await button(page, "Watch this radio").click();
  await expect(watched).toBeFocused();
  await expect(watched).toHaveAccessibleDescription(/such as !1234abcd/);
  await watched.fill("!1A2B3C4D");
  await button(page, "Watch this radio").click();
  await expect(watched).toHaveAttribute("aria-invalid", "true");
  await button(page, "Watch this radio").click();
  await expect(advanced).toContainText("BunnyUI now lists !1a2b3c4d.");
  await expect(watched).toHaveValue("");
  const [once, twice] = keysOf("/nodes");
  expect(twice).toBe(once);
  await expectAccessible(page);

  // What the test proved belongs to the settings before the change.
  await page.getByRole("switch", { name: "Listen to this server" }).click();
  await expect(page.getByText("Turned on.", { exact: true })).toBeVisible();
  await expect(advanced).toHaveAttribute("open", "");
  await expect(advanced).not.toContainText("This says nothing about a radio.");
});

test("offers to add the first Meshtastic mesh on the channel keys page", async ({
  page,
}) => {
  const service = new SourceService();
  service.networks = [CORE_MESH];
  await service.install(page);
  await page.goto(`${HOME}/channels`);
  await expect(heading(page)).toHaveText("Channel passwords");
  await expect(
    page.getByText("Advanced: another mesh group", { exact: true }),
  ).toHaveCount(0);
  await field(page, "Name of the new mesh group").fill("First mesh");
  await button(page, "Add mesh group").click();
  await expect(
    page.getByText("Mesh group added: First mesh.", { exact: true }),
  ).toBeVisible();
  await expect(button(page, "Add a password")).toBeVisible();
  await expect(
    page.getByText("Advanced: another mesh group", { exact: true }),
  ).toBeVisible();
});

test("keeps channel keys for Meshtastic meshes, and replaces a key without showing it", async ({
  page,
}) => {
  const service = new SourceService();
  service.networks = [CORE_MESH, MESH, { id: "old-mesh", name: "Old mesh" }];
  service.channels = [
    {
      id: "channel-1",
      network_id: MESH.id,
      name: "LongFast",
      mode: "aes_ccm",
      revision: 4,
      key_set: true,
    },
  ];
  await service.install(page);
  await page.goto(`${HOME}/channels`);
  const mesh = field(page, "Mesh group");
  await expect(mesh.locator("option")).toHaveText([MESH.name, "Old mesh"]);
  const list = page.getByRole("list", {
    name: "Channel passwords",
    exact: true,
  });
  await expect(list).toContainText("Password saved, AES-CCM, version 4");
  await mesh.selectOption("old-mesh");
  await expect
    .poll(() => service.reads.filter((path) => path.endsWith("/channels")))
    .toEqual([`/networks/${MESH.id}/channels`, "/networks/old-mesh/channels"]);
  await mesh.selectOption(MESH.id);
  await expectAccessible(page);

  service.onwrite = async (route, { method }) => {
    if (method !== "PUT") return false;
    await (service.writes.length === 1
      ? problem(route, 422, "invalid_channel_key", "Wrong.")
      : route.fulfill({ json: { ...service.channels[0], revision: 5 } }));
    return true;
  };
  await button(page, "Replace password of LongFast").click();
  await expect(heading(page)).toHaveText("New password for LongFast");
  await expect(heading(page)).toBeFocused();
  const key = field(page, "Password");
  await button(page, "Save password").click();
  await expect(key).toBeFocused();
  await expect(key).toHaveAccessibleDescription(/Enter the password/);
  expect(service.writes).toEqual([]);
  await key.fill("not-a-key");
  await button(page, "Save password").click();
  await expect(alert(page)).toContainText("This is not a channel password.");
  await expect(key).toHaveValue("");
  await key.fill("MDEyMzQ1Njc4OWFiY2RlZg==");
  await button(page, "Save password").click();
  await expect(
    page.getByText("Password saved for LongFast.", { exact: true }),
  ).toBeVisible();
  await expect(heading(page)).toBeFocused();
  // The kind of encryption stays, and the version prevents an overwrite.
  expect(service.writes[1]?.body).toEqual({
    name: "LongFast",
    mode: "aes_ccm",
    key: "MDEyMzQ1Njc4OWFiY2RlZg==",
    revision: 4,
  });

  await openAdvanced(page);
  await field(page, "Name of the new mesh group").fill("Third mesh");
  await button(page, "Add mesh group").click();
  await expect(
    page.getByText("Mesh group added: Third mesh.", { exact: true }),
  ).toBeVisible();
  await expect(mesh.locator("option:checked")).toHaveText("Third mesh");
  expect(service.writes[2]?.body).toEqual({
    name: "Third mesh",
    protocol: "meshtastic",
  });
});

test("reads the state again by itself, and keeps an open form and a new mesh", async ({
  page,
}) => {
  await page.clock.install();
  const service = new SourceService();
  service.direct = [radio({ enabled: true }, { state: "handshake" })];
  await service.install(page);
  await openSource(page, radio());
  const state = page.getByTestId("source-state");
  await expect(state).toContainText("Checking the radio");
  service.direct = [
    radio(
      { enabled: true },
      { state: "upstream_unavailable", radio_firmware: "2.8.0-fixture" },
    ),
  ];
  await page.clock.fastForward(31_000);
  await expect(state).toContainText("The radio does not answer");
  await expect(state).toContainText(
    "An open connection does not prove that the radio is there.",
  );
  await expect(await openAdvanced(page)).toContainText("2.8.0-fixture");
  expect(service.reads.some((path) => path.endsWith("/channels"))).toBe(false);

  await button(page, "Change settings").click();
  await field(page, "Name").fill("Unsaved name");
  service.direct = [radio({ enabled: true })];
  const before = service.reads.length;
  await page.clock.fastForward(31_000);
  await expect.poll(() => service.reads.length).toBeGreaterThan(before);
  await expect(field(page, "Name")).toHaveValue("Unsaved name");
  // The save names the version that the form opened with, so the server can refuse it.
  service.direct = [
    {
      ...radio({ enabled: true, endpoint: "moved.example.invalid" }),
      revision: 4,
    },
  ];
  const later = service.reads.length;
  await page.clock.fastForward(31_000);
  await expect.poll(() => service.reads.length).toBeGreaterThan(later + 3);
  service.onwrite = async (route) => {
    await problem(route, 409, "revision_conflict", "Changed.");
    return true;
  };
  await button(page, "Save").click();
  await expect(alert(page)).toContainText("Someone else changed this");
  expect(service.writes).toHaveLength(1);
  expect(service.writes[0]?.body).toMatchObject({
    name: "Unsaved name",
    revision: 3,
  });
  await button(page, "Show the current settings").click();
  await expect(state).toContainText("Connected");
  service.onwrite = async () => false;

  // A list from before the new mesh arrives after it.
  await page.goto(`${HOME}/channels`);
  await expect(button(page, "Add a password")).toBeVisible();
  let release = (): void => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  let held = false;
  service.onread = async (route, path) => {
    if (path !== "/networks") return false;
    const old = service.networks;
    held = true;
    await released;
    await route.fulfill({ json: old });
    return true;
  };
  await page.clock.fastForward(31_000);
  await expect.poll(() => held).toBe(true);
  await openAdvanced(page);
  await field(page, "Name of the new mesh group").fill("Late mesh");
  await button(page, "Add mesh group").click();
  const mesh = field(page, "Mesh group");
  await expect(mesh.locator("option:checked")).toHaveText("Late mesh");
  const late = page.waitForResponse("**/api/v1/networks");
  release();
  await (await late).finished();
  await page.evaluate(() => fetch("/api/v1/setup/status"));
  await expect(mesh.locator("option:checked")).toHaveText("Late mesh");
});
