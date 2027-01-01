import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Snapshot,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import { expectReflow } from "./page-checks";
import { leaving } from "./radio-mesh";
import {
  backLink,
  clearCenter,
  moveTo,
  openAdvanced,
  openMapOptions,
  openRadioPage,
  openReports,
  radioRow,
  selectionHeading,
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

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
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

async function openWorkspace(page: Page, path = "/nodes"): Promise<void> {
  await page.goto(path);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
}

test("says whether the numbers come from a replay", async ({ page }) => {
  let fixture = true;
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    await route.fulfill({
      response,
      json: {
        ...payload,
        fixture,
        limitations: fixture ? payload.limitations : ["Recorded reports."],
      },
    });
  });
  const covered = page.getByRole("region", {
    name: "When BunnyUI was listening",
    exact: true,
  });
  await openWorkspace(page, "/links");
  await openMapOptions(page);
  await expect(covered).toContainText("Synthetic replay;");
  fixture = false;
  await openWorkspace(page, "/traffic");
  await openMapOptions(page);
  await expect(covered).toContainText("Recorded reports.");
  await expect(covered).not.toContainText("Synthetic replay");
  await expect(covered).toContainText("Counted at");
});

test("coalesces background refreshes without abort starvation or status spam", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  await openWorkspace(page, "/nodes");
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-stream-state",
    "connected",
  );
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-snapshot-cursor",
    /:/,
  );
  let snapshotTick = 0;
  let workspaceTick = 0;
  let backgroundStarted = 0;
  let backgroundAborted = 0;
  let releaseFirstBackground: () => void = () => {};
  const firstBackgroundGate = new Promise<void>((resolveGate) => {
    releaseFirstBackground = resolveGate;
  });

  page.on("requestfailed", (request) => {
    if (
      new URL(request.url()).pathname === "/api/v1/workspace" &&
      !new URL(request.url()).search &&
      backgroundStarted > 0
    )
      backgroundAborted += 1;
  });

  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Snapshot;
    snapshotTick += 1;
    await route.fulfill({
      response,
      json: {
        ...payload,
        cursor: `synthetic-coalesce:${snapshotTick}`,
        occurred_at: new Date(
          Date.parse("2026-12-23T12:00:00Z") + snapshotTick * 1000,
        ).toISOString(),
      },
    });
  });

  await page.route("**/api/v1/workspace*", async (route) => {
    const url = new URL(route.request().url());
    if (url.search) {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    backgroundStarted += 1;
    const current = ++workspaceTick;
    if (current === 1) await firstBackgroundGate;
    await route.fulfill({
      response,
      json: { ...payload, cursor: `synthetic-coalesce:${current}` },
    });
  });

  // The notice offers the same while the stream reconnects.
  await openMapOptions(page);
  const refreshButton = page
    .getByRole("button", { name: "Refresh now", exact: true })
    .last();
  await refreshButton.click();
  await expect.poll(() => backgroundStarted).toBe(1);

  const ticksBeforeRapid = snapshotTick;
  await refreshButton.click();
  await expect.poll(() => snapshotTick).toBeGreaterThan(ticksBeforeRapid);
  await refreshButton.click();
  await expect.poll(() => snapshotTick).toBeGreaterThan(ticksBeforeRapid + 1);
  await expect(page.locator(".mesh-query-status")).toHaveText("");
  expect(backgroundStarted).toBe(1);
  expect(backgroundAborted).toBe(0);

  releaseFirstBackground();
  await expect.poll(() => backgroundStarted).toBe(2);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    "synthetic-coalesce:2",
  );
  expect(backgroundAborted).toBe(0);
});

test("keeps the overlap chooser open across live scene updates", async ({
  page,
}) => {
  let workspaceUpdates = 0;
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    workspaceUpdates += 1;
    const basePosition = {
      latitude: 42.0,
      longitude: -83.0,
      origin: "reported",
      observed_at: "2026-12-23T11:30:00Z",
      freshness: "fresh",
      precision_m: null,
    };
    await route.fulfill({
      response,
      json: {
        ...payload,
        cursor: `synthetic-overlap:${workspaceUpdates}`,
        nodes: [
          {
            id: "synthetic-overlap-alpha",
            name: "Synthetic Overlap Alpha",
            protocol: "meshtastic",
            network_id: "fixture-network",
            source_id: "fixture-radio",
            watched: true,
            context_only: false,
            last_heard: "2026-12-23T11:30:00Z",
            freshness: "fresh",
            position: basePosition,
            position_history: [basePosition],
          },
          {
            id: "synthetic-overlap-beta",
            name: "Synthetic Overlap Beta",
            protocol: "meshtastic",
            network_id: "fixture-network",
            source_id: "fixture-radio",
            watched: false,
            context_only: false,
            last_heard: "2026-12-23T11:25:00Z",
            freshness: "fresh",
            position: basePosition,
            position_history: [basePosition],
          },
        ],
        links: [],
        traffic: [],
      },
    });
  });

  await openWorkspace(page, "/map");
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-ready", "true");
  const canvas = page.locator(".renderer-canvas");
  await canvas.click({ position: await clearCenter(page) });

  const chooser = page.getByRole("dialog", {
    name: "Which radio?",
  });
  await expect(chooser).toBeVisible();
  const searchInput = chooser.getByLabel("Find a radio");
  await searchInput.fill("Alpha");
  const updatesBefore = workspaceUpdates;

  const snapshotResponse = await page.request.get("/api/v1/snapshot");
  const currentSnapshot = (await snapshotResponse.json()) as Snapshot;
  const ridge = currentSnapshot.nodes.find(
    (node) => node.id === "fixture-ridge",
  );
  const toggle = await page.request.put("/api/v1/nodes/fixture-ridge/watched", {
    headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
    data: { watched: !ridge?.watched },
  });
  expect(toggle.status()).toBe(202);

  await expect.poll(() => workspaceUpdates).toBeGreaterThan(updatesBefore);
  await expect(chooser).toBeVisible();
  await expect(searchInput).toHaveValue("Alpha");
  await expect(
    chooser.getByRole("button", { name: /Synthetic Overlap Alpha/ }),
  ).toBeVisible();
  await chooser
    .getByRole("button", { name: /Synthetic Overlap Alpha/ })
    .click();
  await expect(chooser).not.toBeVisible();
  await expect(selectionPanel(page)).toContainText("Synthetic Overlap Alpha");
});

test("confirms a watch change that both bounded results omit from a read of that node", async ({
  page,
}) => {
  // Requests from a shared worker would bypass the routes below.
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  // An unlinked node leaves the watched filter instead of remaining as link context.
  const node = "fixture-repeater";
  const watched = async (): Promise<boolean | undefined> => {
    const response = await page.request.get("/api/v1/snapshot");
    const snapshot = (await response.json()) as Snapshot;
    return snapshot.nodes.find((item) => item.id === node)?.watched;
  };
  const setWatched = async (value: boolean): Promise<void> => {
    const response = await page.request.put(`/api/v1/nodes/${node}/watched`, {
      headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
      data: { watched: value },
    });
    expect(response.status()).toBe(202);
    await expect.poll(watched).toBe(value);
  };
  const original = await watched();
  try {
    await setWatched(false);

    await page.route("**/api/v1/snapshot", async (route) => {
      const response = await route.fetch();
      const payload = (await response.json()) as Snapshot;
      await route.fulfill({
        response,
        json: {
          ...payload,
          nodes: payload.nodes.filter((item) => item.id !== node),
          bounds: { ...payload.bounds, nodes_truncated: true },
        },
      });
    });
    // Hold the receipt until the projection, so the next workspace read omits
    // the node because its change succeeded.
    let releaseReceipt: () => void = () => {};
    const receiptGate = new Promise<void>((resolveGate) => {
      releaseReceipt = resolveGate;
    });
    await page.route(
      `**/api/v1/nodes/${node}/watched`,
      async (route) => {
        const response = await route.fetch();
        await receiptGate;
        await route.fulfill({ response });
      },
      { times: 1 },
    );
    let baseline = "";
    let releaseMatch: () => void = () => {};
    const matchGate = new Promise<void>((resolveGate) => {
      releaseMatch = resolveGate;
    });
    const reads: string[] = [];
    await page.route("**/api/v1/workspace/nodes*", async (route) => {
      reads.push(new URL(route.request().url()).search);
      const attempt = reads.length;
      const response = await route.fetch();
      const payload = (await response.json()) as {
        cursor: string;
        items: Workspace["nodes"];
      };
      if (attempt > 2) {
        await matchGate;
        await route.fulfill({ response });
        return;
      }
      // First the desired value at an older cursor, then the opposite value at a
      // newer cursor. Neither one shows the projected change.
      await route.fulfill({
        response,
        json: {
          ...payload,
          cursor: attempt === 1 ? baseline : payload.cursor,
          items: payload.items.map((item) => ({
            ...item,
            watched: attempt === 1,
          })),
        },
      });
    });

    await openWorkspace(page, "/nodes?watched=false");
    await radioRow(page, /Fixture Repeater/).click();
    const inspector = selectionPanel(page);
    const outside = inspector.getByText("Your filters leave this out", {
      exact: true,
    });
    const status = inspector.getByRole("status");
    const queued = status.filter({ hasText: "Saving…" });
    await expect(outside).toHaveCount(0);
    baseline =
      (await page.getByTestId("mesh-workspace").getAttribute("data-cursor")) ??
      "";
    await inspector.getByRole("button", { name: "Watch", exact: true }).click();
    await expect.poll(watched).toBe(true);
    expect(reads).toEqual([]);
    releaseReceipt();

    await expect(queued).toBeVisible();
    await expect(outside).toBeVisible();
    await expect.poll(() => reads.length, { timeout: 8_000 }).toBe(3);
    await expect(queued).toBeVisible();
    await expect(
      inspector.getByRole("button", { name: /^(Watch|Stop watching)$/ }),
    ).toBeDisabled();

    releaseMatch();
    await expect(status.filter({ hasText: "Saved." })).toBeVisible();
    // The retained node shows the confirmed value but stays outside the result.
    await expect(
      inspector.getByRole("button", { name: "Stop watching", exact: true }),
    ).toBeDisabled();
    await expect(outside).toBeVisible();
    expect(reads).toEqual(Array(3).fill(`?node=${node}&limit=1`));
  } finally {
    await setWatched(original ?? false);
  }
});

test("reauthenticates on 401 from node inspector subpanels while keeping drafts intact", async ({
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
  await openWorkspace(page, "/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  const inspector = await openRadioPage(page, "Place on the map");
  await inspector.getByLabel("Latitude", { exact: true }).fill("12.5");
  await inspector.getByLabel("Longitude", { exact: true }).fill("34.5");

  await page.route(
    "**/api/v1/nodes/*/position-override",
    async (route) => {
      await route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({
          code: "auth_required",
          detail: "Sign in again.",
        }),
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
        body: JSON.stringify({
          username: metadata.username,
          permissions: ["observe:read", "admin"],
          session_id: "synthetic-reauth-session",
        }),
      });
    },
    { times: 1 },
  );

  await inspector
    .getByRole("button", { name: "Put it here", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Sign in to continue" });
  await expect(dialog).toBeVisible();
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "inert",
    "",
  );
  await dialog.getByLabel("Password", { exact: true }).fill(password);
  await dialog.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(inspector.getByLabel("Latitude", { exact: true })).toHaveValue(
    "12.5",
  );
  await expect(inspector.getByLabel("Longitude", { exact: true })).toHaveValue(
    "34.5",
  );

  await page.route(
    "**/api/v1/nodes/*/data",
    async (route) => {
      await route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({
          code: "auth_required",
          detail: "Sign in again.",
        }),
      });
    },
    { times: 1 },
  );
  await backLink(page).click();
  // The position was not saved.
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await openRadioPage(page, "Details");
  await expect(dialog).toBeVisible();
  const recoveredMetadata = page.waitForResponse(
    (response) =>
      /\/api\/v1\/nodes\/[^/]+\/data$/.test(new URL(response.url()).pathname) &&
      response.status() !== 401,
  );
  await dialog.getByLabel("Password", { exact: true }).fill(password);
  await dialog.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await recoveredMetadata;
  await expect(selectionHeading(page)).toHaveText("Details");
  await expect(inspector).not.toContainText("Loading the readings…");
});

test("settles historical position overrides immediately and reuses MutationKey on retry", async ({
  page,
}) => {
  await openWorkspace(page, "/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  const inspector = await openRadioPage(page, "Place on the map");
  await inspector.getByLabel("Latitude", { exact: true }).fill("11.25");
  await inspector.getByLabel("Longitude", { exact: true }).fill("22.75");

  const keys: string[] = [];
  await page.route("**/api/v1/nodes/*/position-override", async (route) => {
    const key = route.request().headers()["idempotency-key"];
    if (key) keys.push(key);
    if (keys.length === 1) {
      await route.abort("connectionfailed");
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        work_id: "synthetic-historical-override",
        status: "queued",
        duplicate: false,
      }),
    });
  });

  const submit = inspector.getByRole("button", {
    name: "Put it here",
    exact: true,
  });
  await submit.click();
  await expect(
    inspector.getByRole("alert").filter({ hasText: /./ }),
  ).toContainText("could not be reached");

  await submit.click();
  await expect(
    inspector.getByRole("status").filter({
      hasText:
        "Saved for today's map. This page shows an earlier time, so nothing changes here.",
    }),
  ).toBeVisible({ timeout: 4_000 });
  await expect(inspector).not.toContainText("could not confirm");
  await expect(submit).toBeEnabled();
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
});

test("reloads access state during in-flight pagination and uses unique semantic confirmation dialogs", async ({
  page,
}) => {
  const credentialName = `Review race ${randomUUID().slice(0, 8)}`;
  let auditPageStarted = false;
  let releaseAuditPage: () => void = () => {};
  const auditPageGate = new Promise<void>((resolveGate) => {
    releaseAuditPage = resolveGate;
  });

  await page.route("**/api/v1/auth/audit*", async (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("after") === "synthetic-audit-page-2") {
      auditPageStarted = true;
      await auditPageGate;
      try {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ items: [], next_cursor: null }),
        });
      } catch {
        /* Aborted when a full reload supersedes in-flight pagination. */
      }
      return;
    }
    const response = await route.fetch();
    const payload = (await response.json()) as {
      items: unknown[];
      next_cursor: string | null;
    };
    await route.fulfill({
      response,
      json: { ...payload, next_cursor: "synthetic-audit-page-2" },
    });
  });

  await page.goto("/settings/access");
  await expect(
    page.getByRole("heading", { name: "Sharing and access", exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "New API key", exact: true }).click();
  await page.getByLabel("Name of the key").fill(credentialName);
  await page
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  await page
    .getByRole("button", { name: "I saved this key", exact: true })
    .click();

  const advanced = await openAdvanced(page);
  await advanced
    .getByRole("button", { name: "Show more", exact: true })
    .click();
  await expect.poll(() => auditPageStarted).toBe(true);

  let releaseDelete: () => void = () => {};
  const deleteGate = new Promise<void>((resolveGate) => {
    releaseDelete = resolveGate;
  });
  let deleteStarted = false;
  await page.route(
    "**/api/v1/auth/credentials/*",
    async (route) => {
      if (route.request().method() !== "DELETE") {
        await route.continue();
        return;
      }
      deleteStarted = true;
      await deleteGate;
      await route.continue();
    },
    { times: 1 },
  );

  await page
    .getByRole("button", { name: `Remove key ${credentialName}`, exact: true })
    .click();
  const dialog = page.getByRole("dialog", {
    name: `Remove the API key ${credentialName}?`,
  });
  await expect(dialog).toBeVisible();
  const labelledBy = await dialog.getAttribute("aria-labelledby");
  const describedBy = await dialog.getAttribute("aria-describedby");
  expect(labelledBy).toBeTruthy();
  expect(describedBy).toBeTruthy();
  expect(labelledBy).not.toBe("confirm-title");
  expect(describedBy).not.toBe("confirm-description");
  await expect(page.locator(`[id="${labelledBy}"]`)).toHaveText(
    `Remove the API key ${credentialName}?`,
  );

  await dialog.getByRole("button", { name: "Remove key", exact: true }).click();
  await expect.poll(() => deleteStarted).toBe(true);
  await expect(
    dialog.getByRole("button", { name: "Removing…", exact: true }),
  ).toBeDisabled();
  releaseDelete();

  await expect(dialog).not.toBeVisible();
  await expect(
    page
      .getByRole("list", { name: "Old API keys", exact: true })
      .getByRole("listitem")
      .filter({ hasText: credentialName }),
  ).toContainText("Removed");
  await expect(
    page.getByRole("button", {
      name: `Remove key ${credentialName}`,
      exact: true,
    }),
  ).toHaveCount(0);
  releaseAuditPage();
});

test("explains cached neighbor repeats and each link's freshness limit", async ({
  page,
}) => {
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as Workspace;
    const neighbor = data.links.find(
      (link) => link.evidence === "reported_neighbor",
    );
    expect(neighbor).toBeDefined();
    if (!neighbor)
      throw new Error("The synthetic fixture needs neighbor evidence");
    neighbor.possibly_cached_repeats = 7;
    neighbor.freshness_seconds = 7200;
    neighbor.sample_count = 2;
    neighbor.known_signal_samples = 1;
    await route.fulfill({ response, json: data });
  });
  await openWorkspace(page, "/links");
  const evidence = await openReports(page);
  for (const width of [1440, 320]) {
    await page.setViewportSize({ width, height: 900 });
    const neighbor = evidence
      .getByRole("row")
      .filter({ hasText: "Possibly cached repeats: 7." });
    await expect(neighbor).toHaveCount(1);
    await expect(neighbor).toContainText(
      "1 known signal sample of 2 independent evidence samples.",
    );
    await expect(neighbor).toContainText("Freshness limit: 2 hours");
    await expectReflow(page);
  }
});

test("keeps the traffic chart inside a narrow page and beside large text", async ({
  page,
}) => {
  await openWorkspace(page, "/traffic");
  const chart = page.getByTestId("mesh-traffic-chart");
  await expect(chart).toBeVisible();
  for (const [width, size] of [
    [320, "100%"],
    [320, "200%"],
    [1280, "200%"],
  ] as const) {
    await page.setViewportSize({ width, height: 800 });
    await page.evaluate((fontSize) => {
      document.documentElement.style.fontSize = fontSize;
    }, size);
    await expectReflow(page);
    const box = await chart.boundingBox();
    expect(box?.x ?? -1).toBeGreaterThanOrEqual(0);
    expect((box?.x ?? 0) + (box?.width ?? 9999)).toBeLessThanOrEqual(width);
  }
});

test("shows the object that Back selects, and never the one selected last", async ({
  page,
}) => {
  await openWorkspace(page, "/nodes");
  const heading = selectionHeading(page);
  const list = page.locator(".radio-rows");
  await list.getByRole("button", { name: /Fixture Repeater/ }).click();
  await expect(heading).toHaveText("Fixture Repeater");
  const repeater = new URL(page.url()).searchParams.get("selected");
  await backLink(page).click();
  await openMapOptions(page);
  await page
    .getByLabel("Kind of radio", { exact: true })
    .selectOption("meshtastic");
  await page
    .getByRole("button", { name: "Apply filters", exact: true })
    .click();
  await expect(list.getByText("Fixture Repeater")).toHaveCount(0);
  await list.getByRole("button", { name: /Fixture Ridge/ }).click();
  await expect(heading).toHaveText("Fixture Ridge");

  // An address from the history can select what the filters now leave out.
  const address = new URL(page.url());
  address.searchParams.set("selected", repeater ?? "");
  await moveTo(page, address.href);
  await expect(heading).toHaveText("Not in this view");
  await expect(selectionPanel(page).getByText("Fixture Ridge")).toHaveCount(0);
});
