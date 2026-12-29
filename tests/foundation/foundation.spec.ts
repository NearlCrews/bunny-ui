import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { type Browser, expect, type Page, test } from "@playwright/test";
import {
  createClient,
  createConfig,
} from "../../contracts/foundation-client/client";
import {
  snapshotApiV1SnapshotGet,
  watchApiV1NodesIdWatchedPut,
  workspaceApiV1WorkspaceGet,
} from "../../contracts/foundation-client/sdk.gen";
import { expectReflow } from "./page-checks";
import {
  openAdvanced,
  openMapOptions,
  openPlace,
  openRadioPage,
  openReports,
  openSettings,
  openView,
  radioRow,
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
if (
  metadata.fixture_only !== true ||
  new URL(metadata.origin).hostname !== "127.0.0.1"
)
  throw new Error("An isolated loopback fixture is required");
const password = readFileSync(metadata.password_file, "utf8").trim();

async function login(page: Page): Promise<void> {
  await page.goto("/nodes");
  await page.getByLabel("Username", { exact: true }).fill(metadata.username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await connected(page);
}

async function connected(page: Page): Promise<void> {
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-stream-state",
    "connected",
  );
  await expect(radioRow(page, /Fixture Ridge/)).toBeVisible();
}

async function logout(page: Page): Promise<void> {
  await openSettings(page, "Account");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Sign in to BunnyUI" }),
  ).toBeVisible();
}

async function accessibleAndCompact(page: Page): Promise<void> {
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
    .analyze();
  expect(
    result.violations.map((item) => ({
      id: item.id,
      impact: item.impact,
      nodes: item.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
  await page.setViewportSize({ width: 320, height: 800 });
  await expectReflow(page);
  await page.setViewportSize({ width: 1440, height: 1000 });
}

// Inspect the worker's live native EventSource objects without reading payloads.
async function sharedStreams(
  browser: Browser,
  duringRefresh?: () => Promise<void>,
): Promise<{ workers: number; streams: number }> {
  const cdp = await browser.newBrowserCDPSession();
  let sessionId: string | undefined;
  try {
    const targets = await cdp.send("Target.getTargets");
    const workers = targets.targetInfos.filter(
      (target) =>
        target.type === "shared_worker" &&
        target.url.startsWith(metadata.origin),
    );
    if (workers.length !== 1 || !workers[0])
      return { workers: workers.length, streams: 0 };
    ({ sessionId } = await cdp.send("Target.attachToTarget", {
      targetId: workers[0].targetId,
      flatten: false,
    }));
    let nextId = 0;
    async function command(
      method: string,
      params: Record<string, unknown>,
    ): Promise<Record<string, unknown>> {
      const id = ++nextId;
      return new Promise((resolveCommand, reject) => {
        const timeout = setTimeout(
          () => reject(new Error("Worker inspection timed out")),
          5_000,
        );
        const listener = (event: {
          sessionId: string;
          message: string;
        }): void => {
          if (event.sessionId !== sessionId) return;
          const message = JSON.parse(event.message) as {
            id?: number;
            result?: Record<string, unknown>;
            error?: unknown;
          };
          if (message.id !== id) return;
          clearTimeout(timeout);
          cdp.off("Target.receivedMessageFromTarget", listener);
          if (message.error) reject(new Error("Worker inspection failed"));
          else resolveCommand(message.result ?? {});
        };
        cdp.on("Target.receivedMessageFromTarget", listener);
        void cdp
          .send("Target.sendMessageToTarget", {
            sessionId,
            message: JSON.stringify({ id, method, params }),
          })
          .catch(reject);
      });
    }
    if (duringRefresh) {
      let snapshots = 0;
      const observe = (event: { sessionId: string; message: string }): void => {
        if (event.sessionId !== sessionId) return;
        const message = JSON.parse(event.message) as {
          method?: string;
          params?: { request?: { url?: string } };
        };
        const url = message.params?.request?.url;
        if (
          message.method === "Network.requestWillBeSent" &&
          url &&
          new URL(url).pathname === "/api/v1/snapshot"
        )
          snapshots += 1;
      };
      cdp.on("Target.receivedMessageFromTarget", observe);
      try {
        await command("Network.enable", {});
        await duringRefresh();
        await expect.poll(() => snapshots).toBeGreaterThan(0);
      } finally {
        cdp.off("Target.receivedMessageFromTarget", observe);
      }
    }
    await command("Runtime.enable", {});
    const prototype = await command("Runtime.evaluate", {
      expression: "EventSource.prototype",
    });
    const prototypeId = (prototype.result as { objectId: string }).objectId;
    const objects = await command("Runtime.queryObjects", {
      prototypeObjectId: prototypeId,
    });
    const objectId = (objects.objects as { objectId: string }).objectId;
    const counted = await command("Runtime.callFunctionOn", {
      objectId,
      functionDeclaration:
        "function() { return this.filter(item => item.readyState === 1).length; }",
      returnByValue: true,
    });
    return {
      workers: workers.length,
      streams: (counted.result as { value: number }).value,
    };
  } finally {
    if (sessionId) await cdp.send("Target.detachFromTarget", { sessionId });
    await cdp.detach();
  }
}

test.describe("compiled foundation", () => {
  test("claims the instance, projects watched state, and preserves directional evidence", async ({
    page,
  }) => {
    const setupToken = readFileSync(metadata.setup_token_file, "utf8").trim();
    const status = await page.request.get("/api/v1/setup/status");
    const { claimed } = (await status.json()) as { claimed: boolean };
    expect(claimed).toBe(false);
    await page.goto("/nodes");
    await expect(
      page.getByRole("heading", { name: "Set up BunnyUI" }),
    ).toBeVisible();
    await page.getByLabel("Setup token").fill(setupToken);
    await page.getByLabel("Username", { exact: true }).fill(metadata.username);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create owner account" }).click();
    await connected(page);
    await openView(page, "Links");
    const pairs = page.getByRole("table", { name: "Links between two radios" });
    await expect(pairs).toContainText("Fixture Base and Fixture Ridge");
    const evidence = await openReports(page);
    await expect(evidence.getByRole("row").nth(1)).toBeVisible();
    await expect(evidence).toContainText("Fixture Ridge → to Fixture Base");
    await expect(evidence).toContainText("reported by Fixture Base");
    const neighbor = evidence
      .getByRole("row")
      .filter({ hasText: "Named by a radio as its neighbor" });
    await expect(neighbor).toContainText("-5.0 dB");
    await expect(neighbor).toContainText("2 known signal samples");
    await expect(neighbor).toContainText("3 independent evidence samples");
    await expect(neighbor).not.toContainText("Fixture Base → to Fixture Ridge");
    const reception = evidence
      .getByRole("row")
      .filter({ hasText: "Heard by your radio" });
    await expect(reception).toContainText("+9.0 dB");
    await openPlace(page, "Map");
    await radioRow(page, /Fixture Ridge/).click();
    await page.getByRole("button", { name: "Watch", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Stop watching", exact: true }),
    ).toBeEnabled();
    await expect(
      page.getByRole("status").filter({ hasText: "Saved." }),
    ).toBeVisible();
    await accessibleAndCompact(page);
    const screenshots = resolve(".cache/bunny-ui/reviews/m1-ui");
    mkdirSync(screenshots, { recursive: true, mode: 0o700 });
    await page.screenshot({
      path: resolve(screenshots, "workspace-desktop.png"),
      fullPage: true,
    });
    await page.setViewportSize({ width: 320, height: 800 });
    await page.screenshot({
      path: resolve(screenshots, "workspace-320.png"),
      fullPage: true,
    });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await openPlace(page, "Settings");
    await page.locator('#main .link-row[href="/sources"]').focus();
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", { name: "Connections", exact: true }),
    ).toBeFocused();
    const connections = page.getByRole("list", { name: "Connections" });
    await expect(connections).toContainText("Fixture Meshtastic");
    await expect(connections).toContainText("Fixture MeshCore");
    await openSettings(page, "Plugins");
    await expect(page.getByRole("heading", { name: "Plugins" })).toBeFocused();
    await expect(
      page.getByRole("list", { name: "Plugins", exact: true }),
    ).toContainText("bunnyui.fixture");
    await logout(page);
  });

  test("shows a scoped credential once and enforces the generated external SDK boundary", async ({
    page,
  }) => {
    await login(page);
    await openSettings(page, "Sharing and access");
    await expect(
      page.getByRole("heading", {
        name: "Sharing and access",
        exact: true,
      }),
    ).toBeFocused();
    await accessibleAndCompact(page);
    await page.getByRole("link", { name: "New API key", exact: true }).click();
    await page.getByLabel("Name of the key").fill("foundation observer");
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("heading", {
        name: "Save this key now",
        exact: true,
      }),
    ).toBeFocused();
    const tokenField = page.getByLabel("Key for foundation observer");
    await expect(tokenField).toBeVisible();
    const token = await tokenField.inputValue();
    if (!token.startsWith("ht_api_"))
      throw new Error("The issued credential has an invalid format");
    const client = createClient(createConfig({ baseUrl: metadata.origin }));
    const snapshot = await snapshotApiV1SnapshotGet({
      client,
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(snapshot.response?.status).toBe(200);
    expect(snapshot.data?.fixture).toBe(true);
    expect(snapshot.data?.nodes.length).toBe(3);
    const unified = await workspaceApiV1WorkspaceGet({
      client,
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(unified.response?.status).toBe(200);
    expect(unified.data?.fixture).toBe(true);
    expect(unified.data?.statistics.nodes).toBe(3);
    expect(unified.data?.statistics.receptions).toBeGreaterThan(
      unified.data?.statistics.logical_packets ?? 0,
    );
    const forbidden = await watchApiV1NodesIdWatchedPut({
      client,
      path: { id: "fixture-ridge" },
      body: { watched: false },
      headers: {
        Authorization: `Bearer ${token}`,
        "Idempotency-Key": randomUUID(),
      },
    });
    expect(forbidden.response?.status).toBe(403);
    await page.getByRole("button", { name: "I saved this key" }).click();
    await expect(tokenField).toHaveCount(0);
    await page.reload();
    await expect(
      page.getByRole("heading", {
        name: "Sharing and access",
        exact: true,
      }),
    ).toBeVisible();
    await expect(tokenField).toHaveCount(0);
    const remove = page.getByRole("button", {
      name: "Remove key foundation observer",
      exact: true,
    });
    await remove.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", {
      name: "Remove the API key foundation observer?",
    });
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(remove).toBeFocused();
    await remove.press("Enter");
    await dialog
      .getByRole("button", { name: "Remove key", exact: true })
      .click();
    await expect(remove).toHaveCount(0);
    await openAdvanced(page);
    await expect(
      page.getByRole("list", { name: "Old API keys", exact: true }),
    ).toContainText("Removed");
    const rejected = await snapshotApiV1SnapshotGet({
      client,
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(rejected.response?.status).toBe(401);
    // An invalid explicit bearer must not fall back to this browser's valid cookie.
    const cookieFallback = await page.request.get("/api/v1/snapshot", {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(cookieFallback.status()).toBe(401);
    await logout(page);
  });

  test("shares one live stream across tabs and synchronizes logout and expiry", async ({
    page,
    context,
    browser,
  }) => {
    await login(page);
    const second = await context.newPage();
    await second.goto("/nodes");
    await connected(second);
    await expect
      .poll(() => sharedStreams(browser))
      .toEqual({ workers: 1, streams: 1 });
    for (const tab of [page, second])
      await radioRow(tab, /Fixture Ridge/).click();
    await page
      .getByRole("button", { name: "Stop watching", exact: true })
      .click();
    for (const tab of [page, second])
      await expect(
        tab.getByRole("button", { name: "Watch", exact: true }),
      ).toBeEnabled();
    let releaseRead: () => void = () => {};
    const readGate = new Promise<void>((resolveGate) => {
      releaseRead = resolveGate;
    });
    let confirmRead: () => void = () => {};
    const readStarted = new Promise<void>((resolveStarted) => {
      confirmRead = resolveStarted;
    });
    await second.route(
      "**/api/v1/nodes/fixture-ridge/data",
      async (route) => {
        confirmRead();
        await readGate;
        await route.continue();
      },
      { times: 1 },
    );
    await openRadioPage(second, "Details");
    await readStarted;
    await page.route(
      "**/api/v1/auth/logout",
      async (route) => {
        const response = await route.fetch();
        releaseRead();
        await expect(
          second.getByRole("dialog", { name: "Sign in to continue" }),
        ).toBeVisible();
        await route.fulfill({ response });
      },
      { times: 1 },
    );
    try {
      await logout(page);
    } finally {
      releaseRead();
    }
    await expect(
      second.getByRole("heading", { name: "Sign in to BunnyUI" }),
    ).toBeVisible();
    await expect
      .poll(async () => (await sharedStreams(browser)).streams)
      .toBe(0);
    await login(page);
    await second.reload();
    await connected(second);
    await openMapOptions(page);
    await page.getByLabel("Radio", { exact: true }).fill("Ridge");
    const identityResponse = await page.request.get("/api/v1/auth/me");
    const identity = (await identityResponse.json()) as {
      session_id: string;
    };
    execFileSync(
      process.env.BUNNY_UI_BROWSER_PYTHON ?? "python",
      [
        "scripts/test_foundation_browser.py",
        "--state",
        state,
        "--expire-session",
        identity.session_id,
      ],
      {
        cwd: resolve(import.meta.dirname, "../.."),
        stdio: "pipe",
        timeout: 15_000,
      },
    );
    for (const tab of [page, second])
      await expect(
        tab.getByRole("dialog", { name: "Sign in to continue" }),
      ).toBeVisible();
    await page.keyboard.press("Escape");
    const expired = page.getByRole("dialog", { name: "Sign in to continue" });
    await expect(expired).toBeVisible();
    await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
      "inert",
      "",
    );
    await expired.getByLabel("Password", { exact: true }).fill(password);
    await expired.getByRole("button", { name: "Sign in", exact: true }).click();
    await connected(page);
    await expect(page.getByLabel("Radio", { exact: true })).toHaveValue(
      "Ridge",
    );
    await second.close();
    await logout(page);
  });

  test("keeps the catalog offline, keyboard accessible, and usable at 320 pixels", async ({
    page,
  }) => {
    const forbidden: string[] = [];
    await page.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== metadata.origin || url.pathname.startsWith("/api/")) {
        forbidden.push(`${url.origin}${url.pathname}`);
        await route.abort();
      } else await route.continue();
    });
    await page.goto("/catalog");
    await expect(
      page.getByRole("heading", {
        name: "The workspace, consistently built",
      }),
    ).toBeVisible();
    const run = page.getByRole("button", { name: "Run local example" });
    await run.focus();
    await page.keyboard.press("Enter");
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "Local example completed 1 time." }),
    ).toBeVisible();
    const open = page.getByRole("button", { name: "Open confirmation" });
    await open.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", {
      name: "Reset the local example?",
    });
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Cancel", exact: true }),
    ).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(
      dialog.getByRole("button", { name: "Reset local counter" }),
    ).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(
      dialog.getByRole("button", { name: "Cancel", exact: true }),
    ).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(open).toBeFocused();
    const outcome = page.getByLabel("Rule outcome", { exact: true });
    await outcome.selectOption("Missed time");
    await expect(
      page.locator(".rule-steps").filter({ hasText: "Skipped" }),
    ).toContainText("while BunnyUI was not running");
    await page
      .getByLabel("Message state", { exact: true })
      .selectOption("Not confirmed");
    await expect(
      page.locator(".message").getByText("It may still have arrived"),
    ).toBeVisible();
    const accessibility = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
      .analyze();
    expect(
      accessibility.violations.map((item) => ({
        id: item.id,
        impact: item.impact,
        nodes: item.nodes.map((node) => node.target),
      })),
    ).toEqual([]);
    await page.setViewportSize({ width: 320, height: 800 });
    await expect(run).toBeVisible();
    const layout = await page.evaluate(() => ({
      reducedMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
      runningAnimations: document
        .getAnimations()
        .filter((animation) => animation.playState === "running").length,
    }));
    await expectReflow(page);
    expect(layout.reducedMotion).toBe(true);
    expect(layout.runningAnimations).toBe(0);
    expect(forbidden).toEqual([]);
  });

  test("bounds a watch confirmation superseded by a later real projection", async ({
    page,
    browser,
  }) => {
    await login(page);
    await page.clock.install();
    await radioRow(page, /Fixture Ridge/).click();
    await expect(
      page.getByRole("button", { name: "Watch", exact: true }),
    ).toBeEnabled();
    let releaseReceipt: () => void = () => {};
    const release = new Promise<void>((resolveReceipt) => {
      releaseReceipt = resolveReceipt;
    });
    let receiptStatus = 0;
    await page.route(
      "**/api/v1/nodes/fixture-ridge/watched",
      async (route) => {
        const response = await route.fetch();
        receiptStatus = response.status();
        await release;
        await route.fulfill({ response });
      },
      { times: 1 },
    );
    await page.getByRole("button", { name: "Watch", exact: true }).click();
    await expect.poll(() => receiptStatus).toBe(202);
    async function watched(): Promise<boolean | undefined> {
      const response = await page.request.get("/api/v1/snapshot");
      const snapshot = (await response.json()) as {
        nodes: Array<{ id: string; watched: boolean }>;
      };
      return snapshot.nodes.find((node) => node.id === "fixture-ridge")
        ?.watched;
    }
    // Hold the genuine accepted response while another real client supersedes its projection.
    await expect.poll(watched).toBe(true);
    const opposite = await page.request.put(
      "/api/v1/nodes/fixture-ridge/watched",
      {
        headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
        data: { watched: false },
      },
    );
    expect(opposite.status()).toBe(202);
    await expect.poll(watched).toBe(false);
    // The page must hold the later projection before the older receipt arrives.
    // Otherwise the superseded projection could still confirm the change.
    await expect
      .poll(async () => {
        const response = await page.request.get("/api/v1/snapshot");
        const { cursor } = (await response.json()) as { cursor: string };
        const displayed = await page
          .getByTestId("foundation-workspace")
          .getAttribute("data-snapshot-cursor");
        return displayed === cursor;
      })
      .toBe(true);
    releaseReceipt();
    await expect(
      page.getByRole("status").filter({ hasText: "Saving…" }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Watch", exact: true }),
    ).toBeDisabled();
    const streams = await sharedStreams(browser, async () => {
      await page.clock.fastForward(12_001);
    });
    expect(streams).toEqual({ workers: 1, streams: 1 });
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "BunnyUI could not confirm the change." }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Watch", exact: true }),
    ).toBeEnabled();
    await logout(page);
  });
});
