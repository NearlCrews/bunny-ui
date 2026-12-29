import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  type Browser,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Snapshot,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import {
  controlEvents,
  emitEvent,
  refreshObservations,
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

test.beforeEach(async ({ context }) => {
  await context.addCookies(authenticatedState.cookies);
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

async function openNodes(page: Page): Promise<void> {
  await page.goto("/nodes");
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-stream-state",
    "connected",
  );
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
}

interface ReadCounts {
  snapshots: number;
  workspaces: number;
  activeSnapshots: number;
  activeWorkspaces: number;
  overlap: number;
}

/** Count reads, and serve the cursor that the test controls. */
async function countReads(
  page: Page,
  cursor: () => string,
): Promise<ReadCounts> {
  const counts: ReadCounts = {
    snapshots: 0,
    workspaces: 0,
    activeSnapshots: 0,
    activeWorkspaces: 0,
    overlap: 0,
  };
  await page.route("**/api/v1/snapshot", async (route) => {
    counts.snapshots += 1;
    counts.activeSnapshots += 1;
    const current = cursor();
    const response = await route.fetch();
    const payload = (await response.json()) as Snapshot;
    counts.activeSnapshots -= 1;
    await route.fulfill({ response, json: { ...payload, cursor: current } });
  });
  await page.route("**/api/v1/workspace*", async (route) => {
    counts.workspaces += 1;
    counts.activeWorkspaces += 1;
    counts.overlap = Math.max(counts.overlap, counts.activeWorkspaces);
    const current = cursor();
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    counts.activeWorkspaces -= 1;
    await route.fulfill({ response, json: { ...payload, cursor: current } });
  });
  return counts;
}

/** Wait for reads that the page already started, without moving its clock. */
async function settleReads(page: Page, counts: ReadCounts): Promise<void> {
  // This later request completes only after earlier ones reach their routes.
  await page.evaluate(async () => {
    await fetch("/api/v1/setup/status");
  });
  await expect
    .poll(() => counts.activeSnapshots + counts.activeWorkspaces)
    .toBe(0);
}

test("bounds snapshot and workspace reads during a minute of steady events", async ({
  page,
}) => {
  await page.clock.install();
  await controlEvents(page);
  let sequence = 1;
  const counts = await countReads(page, () => `synthetic-live:${sequence}`);
  await openNodes(page);

  const started = await page.evaluate(() => Date.now());
  const before = { ...counts };
  for (let second = 0; second < 60; second += 1) {
    sequence += 1;
    await emitEvent(page);
    await page.clock.runFor(1_000);
    await settleReads(page, counts);
  }
  const elapsed = (await page.evaluate(() => Date.now())) - started;
  // One read per minimum interval, one per periodic health check, and one on
  // each edge of the measured period.
  const limit = Math.floor(elapsed / 3_000) + Math.floor(elapsed / 30_000) + 3;
  const snapshots = counts.snapshots - before.snapshots;
  const workspaces = counts.workspaces - before.workspaces;
  expect(elapsed).toBeGreaterThanOrEqual(60_000);
  expect(snapshots).toBeLessThanOrEqual(limit);
  expect(workspaces).toBeLessThanOrEqual(limit);
  expect(snapshots).toBeGreaterThanOrEqual(2);
  expect(workspaces).toBeGreaterThanOrEqual(2);
  expect(counts.overlap).toBe(1);

  // The last event reaches the workspace without another event.
  await expect
    .poll(async () => {
      await page.clock.runFor(1_000);
      return page.getByTestId("mesh-workspace").getAttribute("data-cursor");
    })
    .toBe(`synthetic-live:${sequence}`);
});

test("skips workspace reads for an unchanged cursor until the freshness limit or an explicit refresh", async ({
  page,
}) => {
  await page.clock.install();
  await controlEvents(page);
  const counts = await countReads(page, () => "synthetic-unchanged:1");
  await openNodes(page);
  await settleReads(page, counts);
  await page.clock.runFor(4_000);
  await settleReads(page, counts);

  const before = { ...counts };
  for (let second = 0; second < 10; second += 1) {
    await emitEvent(page);
    await page.clock.runFor(1_000);
    await settleReads(page, counts);
  }
  expect(counts.snapshots).toBeGreaterThan(before.snapshots);
  expect(counts.workspaces).toBe(before.workspaces);

  await refreshObservations(page);
  await expect.poll(() => counts.workspaces).toBe(before.workspaces + 1);

  await settleReads(page, counts);
  // Complete actual responses between clock steps before testing freshness.
  for (let second = 0; second < 32; second += 1) {
    await page.clock.runFor(1_000);
    await emitEvent(page);
    await settleReads(page, counts);
  }
  await expect
    .poll(() => counts.workspaces)
    .toBeGreaterThan(before.workspaces + 1);
});

/** Evaluate an expression in the compiled SharedWorker. */
async function inWorker(browser: Browser, expression: string): Promise<number> {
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
      throw new Error("Expected exactly one shared event worker");
    ({ sessionId } = await cdp.send("Target.attachToTarget", {
      targetId: workers[0].targetId,
      flatten: false,
    }));
    const attached = sessionId;
    return await new Promise<number>((resolveValue, reject) => {
      const timeout = setTimeout(
        () => reject(new Error("Worker evaluation timed out")),
        5_000,
      );
      cdp.on("Target.receivedMessageFromTarget", (event) => {
        if (event.sessionId !== attached) return;
        const message = JSON.parse(event.message) as {
          id?: number;
          result?: { result?: { value?: number }; exceptionDetails?: unknown };
          error?: unknown;
        };
        if (message.id !== 1) return;
        clearTimeout(timeout);
        const value = message.result?.result?.value;
        if (
          message.error ||
          message.result?.exceptionDetails ||
          typeof value !== "number"
        )
          reject(new Error("Worker evaluation failed"));
        else resolveValue(value);
      });
      cdp
        .send("Target.sendMessageToTarget", {
          sessionId: attached,
          message: JSON.stringify({
            id: 1,
            method: "Runtime.evaluate",
            params: { expression, returnByValue: true },
          }),
        })
        .catch(reject);
    });
  } finally {
    if (sessionId) await cdp.send("Target.detachFromTarget", { sessionId });
    await cdp.detach();
  }
}

// The worker's own timers cannot follow the page clock. Shorten its sweep, and
// let the test move the time that the sweep compares leases against.
const controlWorkerTime = `(() => {
  const now = Date.now.bind(Date);
  const every = globalThis.setInterval.bind(globalThis);
  const NativeEventSource = globalThis.EventSource;
  globalThis.testOffset = 0;
  globalThis.testStreams = [];
  Date.now = () => now() + globalThis.testOffset;
  globalThis.setInterval = (callback, delay) =>
    every(callback, delay === 60000 ? 100 : delay);
  globalThis.EventSource = class extends NativeEventSource {
    constructor(url) {
      super(url);
      globalThis.testStreams.push(this);
    }
  };
  return 0;
})()`;

const openStreams =
  "globalThis.testStreams.filter((stream) => stream.readyState !== 2).length";

async function toggleWatched(page: Page): Promise<string> {
  const response = await page.request.get("/api/v1/snapshot");
  const snapshot = (await response.json()) as Snapshot;
  const ridge = snapshot.nodes.find((node) => node.id === "fixture-ridge");
  if (!ridge) throw new Error("The synthetic fixture needs Fixture Ridge");
  const change = await page.request.put("/api/v1/nodes/fixture-ridge/watched", {
    headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
    data: { watched: !ridge.watched },
  });
  expect(change.status()).toBe(202);
  let cursor = snapshot.cursor;
  await expect
    .poll(async () => {
      const current = await page.request.get("/api/v1/snapshot");
      cursor = ((await current.json()) as Snapshot).cursor;
      return cursor;
    })
    .not.toBe(snapshot.cursor);
  return cursor;
}

test("restores a suspended tab after the shared worker sweeps its lease", async ({
  page,
  browser,
}) => {
  await page.clock.install();
  await openNodes(page);
  const shell = page.getByTestId("foundation-workspace");
  const workspace = page.getByTestId("mesh-workspace");

  // Detach and attach again so that the worker creates its sweep and stream
  // with the controlled functions.
  await inWorker(browser, controlWorkerTime);
  await page.evaluate(() => {
    window.dispatchEvent(new Event("pagehide"));
    window.dispatchEvent(new Event("pageshow"));
  });
  await expect.poll(() => inWorker(browser, openStreams)).toBe(1);

  // A paused page clock sends no heartbeats, as in a frozen tab.
  const suspendAt = (await page.evaluate(() => Date.now())) + 1_000;
  await page.clock.pauseAt(suspendAt);

  const wakeUps = [
    // The next heartbeat arrives when timers resume.
    () => page.clock.runFor(15_000),
    // A person refreshes before any timer runs.
    () => refreshObservations(page),
  ];
  for (const [index, wakeUp] of wakeUps.entries()) {
    await inWorker(
      browser,
      `globalThis.testOffset = ${(index + 1) * 200_000}; 0`,
    );
    await expect.poll(() => inWorker(browser, openStreams)).toBe(0);
    const missed = await toggleWatched(page);
    await expect(shell).not.toHaveAttribute("data-snapshot-cursor", missed);

    await wakeUp();
    await expect(shell).toHaveAttribute("data-snapshot-cursor", missed);
    await expect(shell).toHaveAttribute("data-stream-state", "connected");
    await expect.poll(() => inWorker(browser, openStreams)).toBe(1);
    await expect
      .poll(async () => {
        await page.clock.runFor(1_000);
        return workspace.getAttribute("data-cursor");
      })
      .toBe(missed);
  }
});
