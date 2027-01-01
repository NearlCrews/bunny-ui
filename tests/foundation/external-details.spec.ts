import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { type APIRequestContext, expect, test } from "@playwright/test";
import type { NodeData } from "../../contracts/foundation-client/types.gen";
import { expectAccessible } from "./page-checks";
import { leaving } from "./radio-mesh";
import {
  backLink,
  fact,
  mapOptions,
  openAdvanced,
  openInspector,
  openMapOptions,
  openPlace,
  openRadioPage,
  openReports,
  openSettings,
  refreshExpiredSession,
  selectionHeading,
  selectionPanel,
  stopLiveUpdates,
} from "./workspace-controls";
import {
  makeLink,
  makeNode,
  makePacket,
  makeSnapshot,
  makeWorkspace,
} from "./workspace-data";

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
  // Page routes own synthetic snapshots; the real worker has separate coverage.
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", { value: undefined });
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      await route.abort();
    } else {
      await route.continue();
    }
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

function problem503() {
  return {
    status: 503,
    contentType: "application/problem+json",
    json: {
      status: 503,
      code: "service_unavailable",
      detail: "The service is temporarily unavailable.",
      request_id: "synthetic-503",
      errors: [],
    },
  };
}

test("never claims that no plugin is installed while the list cannot be read", async ({
  page,
}) => {
  let fails = true;
  await page.route("**/api/v1/plugins", (route) =>
    route.fulfill(
      fails
        ? problem503()
        : {
            json: {
              items: [
                {
                  id: "bunnyui.fixture",
                  version: "1.0.0",
                  contract_version: 1,
                  capabilities: ["observe"],
                  required_permissions: ["observe:read"],
                  lifecycle: ["start", "stop"],
                  configuration_schema: {},
                },
              ],
            },
          },
    ),
  );
  await page.goto("/settings/plugins");
  const main = page.locator("#main");
  await expect(main).toContainText("temporarily unavailable");
  await expect(main).not.toContainText("No plugins are installed.");
  fails = false;
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByRole("list", { name: "Plugins" })).toContainText(
    "bunnyui.fixture",
  );
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(main).not.toContainText("temporarily unavailable");
  await openAdvanced(page);
  await expect(main).toContainText("Contract 1. Can: observe.");
  await expectAccessible(page);
});

test("shows access without false claims, checks a new key, and keeps it through an expired session", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let keysFail = true;
  let logFails = true;
  const made: Array<Record<string, unknown>> = [];
  const token = `ht_api_${"0123456789abcdef".repeat(2)}`;
  const key = {
    id: "key-1",
    name: "Existing observer",
    scopes: ["observe:read"],
    created_at: "2026-12-24T09:00:00Z",
    expires_at: null,
    last_used_at: "2026-12-24T11:50:00Z",
    revoked_at: null,
  };
  await page.route("**/api/v1/auth/credentials**", async (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      made.push(body);
      await route.fulfill({
        status: 201,
        json: { ...key, ...body, id: "key-2", last_used_at: null, token },
      });
    } else if (keysFail) await route.fulfill(problem503());
    else
      await route.fulfill({
        json: {
          items: [
            key,
            {
              ...key,
              id: "key-0",
              name: "Old display",
              revoked_at: "2026-12-24T10:00:00Z",
            },
          ],
          next_cursor: null,
        },
      });
  });
  await page.route("**/api/v1/auth/audit**", (route) =>
    route.fulfill(
      logFails
        ? problem503()
        : {
            json: {
              items: [
                {
                  id: "audit-1",
                  occurred_at: "2026-12-24T10:00:00Z",
                  actor_id: "session:session-current-1",
                  action: "auth.login",
                  target_id: "owner",
                  result: "completed",
                },
              ],
              next_cursor: null,
            },
          },
    ),
  );
  const main = page.locator("#main");
  const button = (name: string) =>
    main.getByRole("button", { name, exact: true });

  await page.goto("/settings/access");
  await expect(main).toContainText("temporarily unavailable");
  await expect(main).not.toContainText("No API keys yet.");
  keysFail = false;
  await button("Try again").click();
  const keys = page.getByRole("list", { name: "API keys", exact: true });
  await expect(keys).toContainText("Existing observer");
  await expect(keys).not.toContainText("Old display");
  await expect(button("Remove key Existing observer")).toBeVisible();

  await openAdvanced(page);
  await expect(page.getByRole("list", { name: "Old API keys" })).toContainText(
    "Old display",
  );
  await expect(button("Remove key Old display")).toHaveCount(0);
  await expect(main).toContainText("temporarily unavailable");
  await expect(main).not.toContainText("Nothing happened.");
  logFails = false;
  await button("Try again").click();
  const log = page.getByRole("list", {
    name: "The last 24 hours",
    exact: true,
  });
  await expect(log).toContainText("Sign-in");
  await expect(log).toContainText("Completed");
  logFails = true;
  await button("Refresh").click();
  await expect(main).toContainText("temporarily unavailable");
  await expect(log).toContainText("Sign-in");

  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await expect(page.locator("#page-heading")).toHaveText("New API key");
  await expect(page.locator("#page-heading")).toBeFocused();
  const name = page.getByLabel("Name of the key", { exact: true });
  const observe = page.locator("#key-permissions input").first();
  const end = page.getByLabel("Stops working at (EST)", { exact: true });
  await observe.uncheck();
  await openAdvanced(page);
  await end.fill("2020-01-01T00:00");
  await button("Generate API key").click();
  await expect(name).toBeFocused();
  await expect(name).toHaveAccessibleDescription(/Enter a name/);
  await expect(observe).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#key-permissions")).toHaveAccessibleDescription(
    "Choose at least one.",
  );
  await expect(end).toHaveAccessibleDescription(/in the future/);
  await expectAccessible(page);
  await name.fill("Fictional display");
  await button("Generate API key").click();
  await expect(observe).toBeFocused();
  await observe.check();
  await button("Generate API key").click();
  await expect(end).toBeFocused();
  await end.fill("2035-06-15T14:30");
  await button("Generate API key").click();
  expect(made).toMatchObject([
    {
      name: "Fictional display",
      scopes: ["observe:read"],
      expires_at: "2035-06-15T18:30:00.000Z",
    },
  ]);

  const shown = page.getByLabel("Key for Fictional display");
  await expect(shown).toHaveValue(token);
  await expect(page.locator("#page-heading")).toBeFocused();
  await expectAccessible(page);
  await page.route("**/api/v1/auth/me", (route) =>
    route.fulfill({
      status: 401,
      json: {
        status: 401,
        code: "authentication_required",
        detail: "Sign in to continue.",
        request_id: "synthetic-401",
        errors: [],
      },
    }),
  );
  await refreshExpiredSession(page);
  await expect(shown).toHaveValue(token);
});

test("keeps live list row order and focus stable, stages new observations, and resets to page 1 on filter clear", async ({
  page,
}) => {
  const heard = (index: number, minutes: number) =>
    makeNode(index, {
      last_heard: new Date(
        Date.parse("2026-12-24T11:59:00Z") - minutes * 60_000,
      ).toISOString(),
    });
  const initialNodes = Array.from({ length: 65 }, (_, index) =>
    heard(index + 1, index + 1),
  );
  const initialPackets = Array.from({ length: 25 }, (_, index) =>
    makePacket(index + 1),
  );
  let liveStage = 0;

  await page.route("**/api/v1/snapshot", async (route) => {
    await route.fulfill({
      json: makeSnapshot([
        {
          id: "src-1",
          name: "Primary Radio",
          protocol: "meshtastic",
          state: "connected",
          capabilities: ["observe"],
        },
      ]),
    });
  });

  await page.route("**/api/v1/workspace**", async (route) => {
    const url = new URL(route.request().url());
    const search = url.searchParams.get("search") ?? "";
    let nodes = initialNodes;
    let packets = initialPackets;
    if (liveStage === 1) {
      nodes = [
        { ...heard(99, 0), id: "node-new", name: "Synthetic Node New" },
        heard(3, 0.1),
        { ...heard(2, 2), name: "Synthetic Node 02 renamed" },
        heard(1, 3),
        ...initialNodes.slice(3),
      ];
      packets = [
        makePacket(99, { id: "pkt-new", packet_type: "nodeinfo" }),
        makePacket(3),
        makePacket(2),
        makePacket(1),
        ...initialPackets.slice(3),
      ];
    }
    if (search) {
      const needle = search.toLowerCase();
      nodes = nodes.filter(
        (item) =>
          item.name.toLowerCase().includes(needle) ||
          item.id.toLowerCase().includes(needle),
      );
      packets = packets.slice(0, 2);
    }
    await route.fulfill({
      json: makeWorkspace({
        cursor: `epoch:${10 + liveStage}`,
        nodes,
        traffic: packets,
      }),
    });
  });

  await page.goto("/nodes");
  const node2Button = page.locator('button[data-node-id="node-02"]');
  await expect(node2Button).toBeVisible();
  await node2Button.focus();
  await expect(node2Button).toBeFocused();

  liveStage = 1;
  await page.evaluate(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });

  const rows = page
    .getByRole("list", { name: "Radios", exact: true })
    .locator("button[data-node-id]");
  const firstRows = () =>
    rows.evaluateAll((buttons) =>
      buttons.slice(0, 3).map((button) => button.getAttribute("data-node-id")),
    );
  const pendingBar = page.getByTestId("mesh-pending-updates");
  await expect(pendingBar).toContainText("1 new radio.");
  await expect(node2Button).toBeFocused();
  // The words of a row change in place.
  await expect(node2Button).toContainText("Synthetic Node 02 renamed");
  expect(await firstRows()).toEqual(["node-01", "node-02", "node-03"]);

  await pendingBar
    .getByRole("button", { name: "Update the list", exact: true })
    .click();
  await expect(pendingBar).toHaveCount(0);
  expect(await firstRows()).toEqual(["node-new", "node-03", "node-02"]);

  await expect(rows).toHaveCount(50);
  await page.getByRole("button", { name: "Show 16 more", exact: true }).click();
  await expect(rows).toHaveCount(66);

  await openMapOptions(page);
  await page.getByLabel("Radio", { exact: true }).fill("Node 05");
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect(rows).toHaveCount(1);
  await page
    .getByRole("form", { name: "Mesh filters" })
    .getByRole("button", { name: "Clear filters", exact: true })
    .click();
  // A new result starts with its first rows again.
  await expect(rows).toHaveCount(50);

  liveStage = 0;
  await page.goto("/traffic");
  await openMapOptions(page);
  const packet2Button = page.locator('button[data-packet-id="pkt-02"]');
  await expect(packet2Button).toBeVisible();
  await packet2Button.focus();
  await expect(packet2Button).toBeFocused();

  liveStage = 1;
  await page.evaluate(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  const trafficPending = page
    .locator(".mesh-traffic")
    .getByTestId("mesh-pending-updates");
  await expect(trafficPending).toBeVisible();
  await expect(trafficPending).toContainText("1 new packet.");
  await expect(packet2Button).toBeFocused();

  await trafficPending
    .getByRole("button", { name: "Update the list", exact: true })
    .click();
  await expect(
    page.locator(".mesh-traffic button[data-packet-id]").first(),
  ).toHaveAttribute("data-packet-id", "pkt-new");
});

test("lists a key that was made after the person went back, and offers an empty form", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const token = `ht_api_${"0123456789abcdef".repeat(2)}`;
  const items: Array<Record<string, unknown>> = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/auth/credentials**", async (route) => {
    if (route.request().method() !== "POST")
      return route.fulfill({ json: { items, next_cursor: null } });
    await held;
    const key = {
      ...route.request().postDataJSON(),
      id: "key-late",
      created_at: "2026-12-24T09:00:00Z",
      expires_at: null,
      last_used_at: null,
      revoked_at: null,
    };
    items.push(key);
    await route.fulfill({ status: 201, json: { ...key, token } });
  });
  await page.goto("/settings/access/new");
  const main = page.locator("#main");
  const name = page.getByLabel("Name of the key", { exact: true });
  await name.fill("Late display");
  await main
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await expect(main).toContainText("No API keys yet.");
  release();
  await expect(
    page.getByRole("list", { name: "API keys", exact: true }),
  ).toContainText("Late display");
  await expect(main).toContainText(
    "The key for Late display was generated after you left its page",
  );
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await expect(name).toHaveValue("");
  await expect(main).not.toContainText(token);
});

test("says at the next visit that a key was made after the person went elsewhere", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/auth/credentials**", async (route) => {
    if (route.request().method() !== "POST")
      return route.fulfill({ json: { items: [], next_cursor: null } });
    await held;
    await route.fulfill({
      status: 201,
      json: {
        ...route.request().postDataJSON(),
        id: "key-late",
        created_at: "2026-12-24T09:00:00Z",
        expires_at: null,
        last_used_at: null,
        revoked_at: null,
        token: "fictional-token",
      },
    });
  });
  await page.goto("/settings/access/new");
  await page
    .getByLabel("Name of the key", { exact: true })
    .fill("Late display");
  await page
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await openPlace(page, "Settings");
  await expect(page).toHaveURL(/\/settings$/);
  const made = page.waitForResponse(
    (response) => response.request().method() === "POST",
  );
  release();
  await (await made).finished();
  await openSettings(page, "Sharing and access");
  const notice = page.getByText(
    /^The key for Late display was generated after you/,
  );
  await expect(notice).toBeVisible();
  await expect(page.locator("#main")).not.toContainText("fictional-token");
  // It is said once.
  await openSettings(page, "Sharing and access");
  await expect(page.locator("#main")).toContainText("No API keys yet.");
  await expect(notice).toHaveCount(0);
});

test("says at the next visit that a key was not made, but not to the next person", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  let release = () => {};
  await page.route("**/api/v1/auth/credentials**", async (route) => {
    if (route.request().method() !== "POST")
      return route.fulfill({ json: { items: [], next_cursor: null } });
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    await route.fulfill({
      status: 429,
      json: { code: "rate_limited", detail: "Wait a minute, then try again." },
    });
  });
  const notice = page.getByText(
    /^The key for Late display was not generated\./,
  );
  async function leaveWhileItIsMade(): Promise<void> {
    await page
      .getByLabel("Name of the key", { exact: true })
      .fill("Late display");
    const asked = page.waitForRequest((request) => request.method() === "POST");
    await page
      .getByRole("button", { name: "Generate API key", exact: true })
      .click();
    await asked;
    await backLink(page).click();
    await leaving(page).getByRole("button", { name: "Leave page" }).click();
    await openPlace(page, "Settings");
    const answered = page.waitForResponse(
      (response) => response.request().method() === "POST",
    );
    release();
    await (await answered).finished();
  }

  await page.goto("/settings/access/new");
  await leaveWhileItIsMade();
  await openSettings(page, "Sharing and access");
  await expect(notice).toBeVisible();

  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await leaveWhileItIsMade();
  await openPlace(page, "Settings");
  await page.locator("#main a[href='/settings/account']").click();
  await page.route("**/api/v1/auth/logout", (route) =>
    route.fulfill({ status: 204 }),
  );
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await page.route("**/api/v1/auth/login", async (route) =>
    route.fulfill({
      json: await (await page.request.get("/api/v1/auth/me")).json(),
    }),
  );
  await page.getByLabel("Username", { exact: true }).fill("someone-else");
  await page.getByLabel("Password", { exact: true }).fill("fictional-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await openSettings(page, "Sharing and access");
  await expect(page.locator("#main")).toContainText("No API keys yet.");
  await expect(notice).toHaveCount(0);
});

test("asks before a link or Back discards typed text", async ({ page }) => {
  await stopLiveUpdates(page);
  await page.goto("/settings");
  await openSettings(page, "Sharing and access");
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  const name = page.getByLabel("Name of the key", { exact: true });
  await name.fill("Kitchen display");

  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(name).toHaveValue("Kitchen display");
  await page.goBack();
  await expect(leaving(page)).toBeVisible();
  await expect(page).toHaveURL(/\/settings\/access\/new$/);
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await expect(page).toHaveURL(/\/settings\/access$/);

  // The button of the form itself needs no question, and an empty form has nothing to lose.
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await name.fill("Kitchen display");
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(page).toHaveURL(/\/settings\/access$/);
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await backLink(page).click();
  await expect(page).toHaveURL(/\/settings\/access$/);
  await expect(leaving(page)).toHaveCount(0);
});

test("distinguishes onboarding, awaiting-packet, filtered-empty, encrypted-key, and query-too-large workspace states", async ({
  page,
}) => {
  type Scenario =
    | "zero_sources"
    | "disabled_sources"
    | "disconnected_sources"
    | "encrypted_only"
    | "too_large";
  let scenario: Scenario = "zero_sources";

  await page.route("**/api/v1/snapshot", async (route) => {
    if (scenario === "zero_sources") {
      await route.fulfill({ json: makeSnapshot([]) });
      return;
    }
    const sourceState =
      scenario === "disabled_sources"
        ? "disabled"
        : scenario === "disconnected_sources"
          ? "upstream_unavailable"
          : "subscribed";
    await route.fulfill({
      json: makeSnapshot([
        {
          id: "src-1",
          name: "Configured Observer",
          protocol: "meshtastic",
          state: sourceState,
          capabilities: ["observe"],
        },
      ]),
    });
  });

  await page.route("**/api/v1/workspace**", async (route) => {
    if (scenario === "too_large") {
      await route.fulfill({
        status: 422,
        contentType: "application/problem+json",
        json: {
          status: 422,
          code: "workspace_query_too_large",
          detail:
            "The dataset exceeds the query budget. Narrow the time range or reduce the configured replay dataset.",
          request_id: "synthetic-422",
          errors: [],
        },
      });
      return;
    }
    if (scenario === "zero_sources") {
      await route.fulfill({
        json: makeWorkspace({
          nodes: [],
          links: [],
          traffic: [],
          sources: [],
          options: {
            protocols: [],
            networks: [],
            sources: [],
            connections: [],
            evidence_types: [],
          },
          coverage: [],
        }),
      });
      return;
    }
    if (
      scenario === "disabled_sources" ||
      scenario === "disconnected_sources"
    ) {
      const sourceState =
        scenario === "disabled_sources" ? "disabled" : "upstream_unavailable";
      await route.fulfill({
        json: makeWorkspace({
          nodes: [],
          links: [],
          traffic: [],
          sources: [
            {
              id: "src-1",
              name: "Configured Observer",
              protocol: "meshtastic",
              state: sourceState,
              capabilities: ["observe"],
              connection: "mqtt",
            },
          ],
          options: {
            protocols: [],
            networks: ["net-1"],
            sources: [{ id: "src-1", name: "Configured Observer" }],
            connections: ["mqtt"],
            evidence_types: [],
          },
          coverage: [],
        }),
      });
      return;
    }
    await route.fulfill({
      json: makeWorkspace({
        nodes: [],
        links: [],
        sources: [
          {
            id: "src-1",
            name: "Broker Observer",
            protocol: "meshtastic",
            state: "subscribed",
            capabilities: ["observe"],
            connection: "mqtt",
          },
        ],
        traffic: [
          makePacket(1, {
            packet_type: "encrypted",
            destination: null,
            receptions: [
              {
                id: "rx-enc-1",
                source_id: "src-1",
                receiver: null,
                received_at: "2026-12-24T11:30:00Z",
                connection: "mqtt",
                ingest_class: "live",
                decode_state: "encrypted_no_matching_key",
                authenticity: "broker_reported",
                via_mqtt: true,
                rssi_dbm: null,
                snr_db: null,
                evidence: "gateway_reported_reception",
                counts_as_traffic: true,
              },
            ],
          }),
        ],
      }),
    });
  });

  for (const address of ["/map", "/nodes"]) {
    scenario = "zero_sources";
    await page.goto(address);
    const heading = page.locator("#page-heading");
    await expect(heading).toHaveText("Connect your radio");
    await expect(
      page.getByRole("link", { name: "Connect a radio", exact: true }),
    ).toHaveAttribute("href", "/sources/add");
    // Nothing to filter, and nothing to group.
    await expect(mapOptions(page)).toHaveCount(0);

    for (scenario of ["disabled_sources", "disconnected_sources"] as const) {
      await page.goto(address);
      await expect(heading).toHaveText("No radios yet");
      await expect(page.locator(".quiet-mesh")).toContainText(
        "None of your connections are working",
      );
      await expect(
        page
          .getByRole("link", { name: "Open Connections", exact: true })
          .last(),
      ).toHaveAttribute("href", "/sources");
    }
  }

  scenario = "encrypted_only";
  await page.goto("/traffic");
  const encryptedNotice = page.locator("#main");
  await expect(encryptedNotice).toContainText(
    "BunnyUI cannot read these packets",
  );
  await expect(encryptedNotice).toContainText("1 packet arrived encrypted");
  await expect(
    encryptedNotice.getByRole("link", {
      name: "Add a channel password",
      exact: true,
    }),
  ).toHaveAttribute("href", "/sources/settings/channels");

  scenario = "too_large";
  await page.goto("/nodes");
  await expect(
    page.getByText("BunnyUI could not load the radios", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/exceeds the query budget/)).toBeVisible();
  await expect(page.getByText("Connect your radio")).toHaveCount(0);
});

test("resolves canonical traffic names, protocol shapes, friendly labels, plural counts, and battery/ratio telemetry", async ({
  page,
}) => {
  const alpha = makeNode(1, {
    id: "node-alpha",
    name: "Alpha Ridge",
    protocol: "meshtastic",
    watched: true,
  });
  const beta = makeNode(2, {
    id: "node-beta",
    name: "Beta Companion",
    protocol: "meshcore",
  });
  const fakeBroadcast = makeNode(3, {
    id: "!ffffffff",
    name: "Fake Broadcast Node",
    protocol: "meshtastic",
  });

  await page.route("**/api/v1/workspace**", async (route) => {
    await route.fulfill({
      json: makeWorkspace({
        nodes: [alpha, beta, fakeBroadcast],
        links: [
          makeLink(1, {
            id: "link-single",
            transmitter: alpha.id,
            receiver: beta.id,
            reporter: beta.id,
            sample_count: 1,
            known_signal_samples: 1,
            freshness_seconds: 7200,
          }),
        ],
        traffic: [
          makePacket(1, {
            id: "pkt-canonical",
            protocol: "meshtastic",
            sender: alpha.id,
            destination: beta.id,
            packet_type: "neighbor_info",
          }),
          makePacket(2, {
            id: "pkt-broadcast",
            protocol: "meshtastic",
            sender: alpha.id,
            destination: "!ffffffff",
            packet_type: "nodeinfo",
          }),
          makePacket(3, {
            id: "pkt-unresolved",
            protocol: "meshcore",
            sender: "unresolved:rx-99",
            destination: "node-outside-cap",
            packet_type: "grp_txt",
          }),
        ],
      }),
    });
  });

  await page.route("**/api/v1/nodes/node-alpha/data", async (route) => {
    const body: NodeData = {
      node_id: "node-alpha",
      native_id: "!1a2b3c4d",
      identity_state: "public_key_verified",
      latest_metadata_at: "2026-12-24T11:50:00Z",
      notes: ["advert_signature_verified"],
      telemetry: [
        {
          name: "battery_level",
          value: 0.72,
          unit: "1",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "live",
          age_unknown: false,
        },
        {
          name: "external_power",
          value: 1,
          unit: "bool",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "live",
          age_unknown: false,
        },
        {
          name: "channel_utilization",
          value: 0.145,
          unit: "1",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "live",
          age_unknown: false,
        },
        {
          name: "packets_received",
          value: 42,
          unit: "1",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "local_report",
          age_unknown: false,
        },
        {
          name: "voltage",
          value: 4.12,
          unit: "V",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "live",
          age_unknown: false,
        },
      ],
    };
    await route.fulfill({ json: body });
  });

  await page.route("**/api/v1/nodes/node-beta/data", async (route) => {
    const body: NodeData = {
      node_id: "node-beta",
      native_id: "aa".repeat(32),
      identity_state: "unverified",
      latest_metadata_at: "2026-12-24T11:50:00Z",
      notes: [],
      telemetry: [
        {
          name: "battery_level",
          value: 1.01,
          unit: "1",
          received_at: "2026-12-24T11:50:00Z",
          source_id: "src-1",
          ingest_class: "live",
          age_unknown: false,
        },
      ],
    };
    await route.fulfill({ json: body });
  });

  await page.goto("/traffic");
  // Bars without a scale and hours without a zone say little.
  await expect(page.locator("figcaption")).toHaveText(
    /Each bar is \d+ (?:hour|minute|second)s?(?: \d+ (?:minute|second)s?)*, and the highest is [\d,]+ packets?\..*Times are in .+\./s,
  );
  await openMapOptions(page);
  const canonicalRow = page.locator('button[data-packet-id="pkt-canonical"]');
  await expect(canonicalRow).toContainText("Neighbor info");
  await expect(canonicalRow).toContainText("Alpha Ridge to Beta Companion");
  await expect(canonicalRow).not.toContainText("node-alpha");

  const broadcastRow = page.locator('button[data-packet-id="pkt-broadcast"]');
  await expect(broadcastRow).toContainText("Radio info");
  await expect(broadcastRow).toContainText("Alpha Ridge to everyone");
  await expect(broadcastRow).not.toContainText("Fake Broadcast Node");

  const unresolvedRow = page.locator('button[data-packet-id="pkt-unresolved"]');
  await expect(unresolvedRow).toContainText("Group text");
  await expect(unresolvedRow).toContainText(
    "Unknown sender to node-outside-cap",
  );

  await canonicalRow.click();
  const inspector = selectionPanel(page);
  await expect(selectionHeading(page)).toHaveText("Neighbor info");
  const packet = await openInspector(page);
  await expect(fact(packet, "Packet type")).toHaveText("neighbor_info");
  await expect(fact(packet, "BunnyUI ID")).toHaveText("pkt-canonical");

  await page.goto("/links");
  const evidence = await openReports(page);
  await expect(evidence).toContainText(
    "1 known signal sample of 1 independent evidence sample.",
  );
  await expect(evidence).not.toContainText("1 evidence samples");
  await expect(evidence).toContainText("Freshness limit: 2 hours");

  await page.goto("/nodes");
  await page.locator('button[data-node-id="node-alpha"]').click();
  await openRadioPage(page, "Details");
  await expect(
    inspector.locator('[data-metric-name="battery_level"]'),
  ).toContainText("72%");
  await expect(
    inspector.locator('[data-metric-name="external_power"]'),
  ).toContainText("External power");
  await expect(
    inspector.locator('[data-metric-name="external_power"]'),
  ).toContainText("Battery charge unknown");
  await expect(
    inspector.locator('[data-metric-name="channel_utilization"]'),
  ).toContainText("14.5%");
  await expect(
    inspector.locator('[data-metric-name="packets_received"]'),
  ).toContainText("42");
  await expect(
    inspector.locator('[data-metric-name="packets_received"]'),
  ).not.toContainText("%");
  await expect(inspector.locator('[data-metric-name="voltage"]')).toContainText(
    "4.12 V",
  );

  await backLink(page).click();
  await expect(selectionHeading(page)).not.toHaveText("Details");
  await backLink(page).click();
  await page.locator('button[data-node-id="node-beta"]').click();
  await openRadioPage(page, "Details");
  const legacyBattery = inspector.locator('[data-metric-name="battery_level"]');
  await expect(legacyBattery).toContainText("External power");
  await expect(legacyBattery).toContainText("Battery charge unknown");
  await expect(legacyBattery).not.toContainText("101%");
  await expect(legacyBattery).not.toContainText("100%");
});

test("exports stroke/motion/layer/shadow tokens, meets coverage contrast, and enforces compact 16px inputs below 768px", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.route("**/api/v1/workspace**", async (route) => {
    await route.fulfill({ json: makeWorkspace() });
  });

  await page.goto("/traffic");
  const tokenChecks = await page.evaluate(() => {
    const root = getComputedStyle(document.documentElement);
    // The build shortens values, so compare what the browser makes of them.
    const probe = document.createElement("i");
    probe.style.transition =
      "opacity var(--motion-feedback) var(--motion-easing)";
    probe.style.boxShadow = "var(--shadow-raised), var(--shadow-modal)";
    document.body.append(probe);
    const { transitionDuration, transitionTimingFunction, boxShadow } =
      getComputedStyle(probe);
    const applied = { transitionDuration, transitionTimingFunction, boxShadow };
    probe.remove();
    return {
      ...applied,
      strokeHairline: root.getPropertyValue("--stroke-hairline").trim(),
      strokeSelected: root.getPropertyValue("--stroke-selected").trim(),
      layerPopover: root.getPropertyValue("--layer-popover").trim(),
      layerModal: root.getPropertyValue("--layer-modal").trim(),
      inferred: root.getPropertyValue("--color-evidence-inferred").trim(),
      chartAxis: root.getPropertyValue("--color-chart-axis").trim(),
    };
  });
  expect(tokenChecks).toMatchObject({
    strokeHairline: "1px",
    strokeSelected: "2px",
    transitionDuration: "0.1s",
    transitionTimingFunction: "cubic-bezier(0.2, 0, 0, 1)",
    layerPopover: "40",
    layerModal: "50",
    boxShadow:
      "rgba(0, 0, 0, 0.24) 0px 8px 24px 0px, rgba(0, 0, 0, 0.4) 0px 16px 48px 0px",
    inferred: "#a7b3ad",
    chartAxis: "#84938f",
  });

  const gapStyle = await page
    .locator(".mesh-chart-gap")
    .first()
    .evaluate((element) => getComputedStyle(element).backgroundImage);
  expect(gapStyle).toContain("rgb(132, 147, 143)");
  expect(gapStyle).not.toContain("0.45");

  await page.goto("/map");
  await page.setViewportSize({ width: 768, height: 900 });
  const at768 = await page.evaluate(() => ({
    compactRuleMatches: matchMedia("(max-width: 47.999rem)").matches,
  }));
  expect(at768.compactRuleMatches).toBe(false);

  await page.setViewportSize({ width: 390, height: 844 });
  const options = await openMapOptions(page);
  const compactFieldFontPx = await options
    .getByLabel("Kind of radio", { exact: true })
    .evaluate((element) =>
      Number.parseFloat(getComputedStyle(element).fontSize),
    );
  expect(compactFieldFontPx).toBeGreaterThanOrEqual(16);
  await expectAccessible(page);
});
