import { expect, type Page, test } from "@playwright/test";
import type {
  FleetRadio,
  OwnerEnrollment,
  OwnerEnrollmentInput,
  OwnerManagement,
  OwnerOperation,
  OwnerPreview,
  OwnerSnapshot,
} from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  reauthenticate,
  renewedSignIn,
} from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectReflow,
  tabTo,
  withPermissions,
} from "./page-checks";

import { radio as mapRadio, serve } from "./radio-mesh";
import { openDetails } from "./workspace-controls";

const signIn = renewedSignIn();
test.beforeEach(async ({ context, request }) => {
  await signIn(context, request);
});

const radio: FleetRadio = {
  id: "meadow",
  name: "Meadow",
  protocol: "meshtastic",
  network_id: "field",
  native_id: "!00000102",
  last_heard_at: null,
  firmware_reports: [],
  sources: [
    {
      source_id: "cabin",
      source_name: "Cabin USB",
      transport: "serial",
      state: "connected",
      kind: "connection",
      reported_at: null,
    },
  ],
};
const home = "/settings/radios/meadow";
const source = "cabin";
const service = "/api/v1/nodes/meadow/management";
const readId = "6ddf1595-94ed-4bac-adb2-6aed38a719c3";
const renameId = "91cdb408-ee0a-43df-8b2c-c83b0389ccf8";

async function fakeOwner(
  page: Page,
  options: {
    available?: boolean;
    previous?: boolean;
    lost?: boolean;
    queued?: boolean;
    legacyId?: boolean;
  } = {},
) {
  const renameLimit = options.legacyId
    ? { rename_blocked_reason: "owner_name_read_only" as const }
    : {};
  let snapshot: OwnerSnapshot | null = options.previous
    ? {
        long_name: radio.name,
        revision: "fresh-owner",
        ...renameLimit,
        read_at: new Date().toISOString(),
      }
    : null;
  const operations = new Map<string, OwnerOperation>();
  const submissions: { action: string; body: unknown; key: string }[] = [];
  let previewCount = 0;
  let reads = 0;
  let denyPreview = false;
  function receipt(
    action: OwnerOperation["action"],
    state: OwnerOperation["state"],
    values: OwnerSnapshot | null,
  ): OwnerOperation {
    return {
      id: action === "read" ? readId : renameId,
      target_id: radio.id,
      source_id: source,
      action,
      state,
      code: null,
      snapshot: values,
      created_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 60_000).toISOString(),
    };
  }
  await page.route("**/api/v1/fleet/meadow", (route) =>
    route.fulfill({ json: radio }),
  );
  await page.route("**/api/v1/nodes/meadow/management**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(service.length);
    if (!path) {
      reads++;
      const info: OwnerManagement = {
        target_id: radio.id,
        source_id: source,
        source_name: "Cabin USB",
        available: options.available ?? true,
        reason:
          options.available === false ? "owner_profile_unqualified" : null,
        snapshot,
        last_operation_id: [...operations.values()].at(-1)?.id ?? null,
      };
      return route.fulfill({ json: info });
    }
    if (path === "/previews") {
      previewCount++;
      if (denyPreview)
        return route.fulfill({
          status: 403,
          json: {
            code: "permission_denied",
            detail: "Settings access changed.",
          },
        });
      const preview: OwnerPreview = {
        source_id: source,
        target_id: radio.id,
        revision: snapshot?.revision ?? "",
        before: snapshot?.long_name ?? "",
        after: req.postDataJSON().long_name,
      };
      return route.fulfill({ json: preview });
    }
    if (path.startsWith("/operations/by-key/")) {
      const op = operations.get(path.split("/").at(-1) ?? "");
      return op
        ? route.fulfill({ json: op })
        : route.fulfill({ status: 404, json: { code: "not_found" } });
    }
    if (path === "/reads" || path === "/changes") {
      const body = req.postDataJSON();
      const key = req.headers()["idempotency-key"] ?? "";
      expect(key).toMatch(/^[a-f\d-]{36}$/);
      const action = path === "/reads" ? "read" : "rename";
      submissions.push({ action, body, key });
      snapshot = {
        long_name: action === "read" ? radio.name : body.long_name,
        revision: `rev-${action}`,
        ...renameLimit,
        read_at: new Date().toISOString(),
      };
      operations.set(
        key,
        options.queued
          ? receipt(action, "queued", null)
          : receipt(action, "verified", snapshot),
      );
      if (options.lost && action === "rename") return route.abort("failed");
      return route.fulfill({
        status: 202,
        json: receipt(action, "queued", null),
      });
    }
    return route.abort();
  });
  return {
    submissions,
    operations,
    previewCount: () => previewCount,
    reads: () => reads,
    deny: () => {
      denyPreview = true;
    },
  };
}

test("reads from one named connection, previews a rename, and checks a lost response by its original key", async ({
  page,
}) => {
  const mock = await fakeOwner(page, { lost: true });
  await page.goto(home);
  await page.getByRole("link", { name: "Radio name", exact: true }).click();
  await expect(page.getByText("No saved name", { exact: true })).toBeVisible();
  expect(mock.submissions).toEqual([]);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Back to radio name" }).click();
  const input = page.getByLabel("Long name", { exact: true });
  await expect(input).toHaveValue("Meadow");
  await input.fill("🥕".repeat(7));
  await page.getByRole("button", { name: "Review changes" }).click();
  await expect(input).toHaveAttribute("aria-invalid", "true");
  expect(mock.previewCount()).toBe(0);
  await input.fill("Meadow Base");
  await page.getByRole("button", { name: "Review changes" }).click();
  const dialog = page.getByRole("dialog", { name: "Change the radio name?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(dialog).toContainText(
    /Current name\s*Meadow\s*New name\s*Meadow Base/,
  );
  await expect(dialog).toContainText("Cabin USB");
  await captureReference(page, "fleet", "name-review");
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  expect(mock.submissions.map((item) => item.action)).toEqual(["read"]);
  await page.getByRole("button", { name: "Review changes" }).click();
  await dialog.getByRole("button", { name: "Apply name change" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*Meadow Base/,
  );
  expect(mock.submissions.map((item) => item.action)).toEqual([
    "read",
    "rename",
  ]);
  expect(mock.submissions[1]?.body).toEqual({
    source_id: source,
    revision: "rev-read",
    long_name: "Meadow Base",
  });
  expect(page.url()).toContain(`/activity/pending/${mock.submissions[1]?.key}`);
  expect(page.url()).not.toContain("Meadow");
  await page.reload();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*Meadow Base/,
  );
  expect(mock.submissions).toHaveLength(2);
  await page.setViewportSize({ width: 320, height: 800 });
  await expectReflow(page);
  await expectAccessible(page);
});

test("clears cached settings following denied preview and offers no live actions for read-only access", async ({
  page,
}) => {
  const mock = await fakeOwner(page, { previous: true });
  await page.goto(`${home}/settings/name`);
  await page.getByLabel("Long name", { exact: true }).fill("New Meadow");
  mock.deny();
  await page.getByRole("button", { name: "Review changes" }).click();
  await expect(
    page.getByText("Permission denied", { exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  await withPermissions(page, ["admin", "observe:read"]);
  await page.reload();
  await expect(
    page.getByText("Saved long name", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toHaveCount(0);
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  expect(mock.submissions).toHaveLength(0);
  await withPermissions(page, ["observe:read", "radio:command"]);
  const reads = mock.reads();
  await page.reload();
  await expect(
    page.getByText("Permission denied", { exact: true }),
  ).toBeVisible();
  expect(mock.reads()).toBe(reads);
});

test("keeps an unqualified connection observational", async ({ page }) => {
  const mock = await fakeOwner(page, { available: false });
  await page.goto(home);
  await expect(
    page.getByText("Observation only", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Radio name", exact: true }),
  ).toHaveCount(0);
  await page.goto(`${home}/settings/name`);
  await expect(
    page.getByText(
      "This firmware and connection have no verified name editor.",
    ),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toHaveCount(0);
  expect(mock.submissions).toHaveLength(0);
});

test("reads a retained mismatch receipt with admin access after a radio leaves the fleet", async ({
  page,
}) => {
  await withPermissions(page, ["admin"]);
  const reads: string[] = [];
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.pathname.includes("/fleet") || req.method() !== "GET")
      reads.push(`${req.method()} ${url.pathname}`);
  });
  const ended = new Date().toISOString();
  const response: OwnerOperation = {
    id: renameId,
    target_id: radio.id,
    source_id: source,
    action: "rename",
    state: "rejected",
    code: "owner_readback_mismatch",
    snapshot: {
      long_name: "Radio's effective name",
      read_at: ended,
      revision: "actual",
    },
    created_at: ended,
    expires_at: ended,
  };
  await page.route(`**/api/v1/management/operations/${renameId}`, (route) =>
    route.fulfill({ json: response }),
  );
  await page.goto(`${home}/activity/${renameId}`);
  await expect(
    page.getByRole("status").filter({
      hasText: "The radio returned different owner settings than expected.",
    }),
  ).toBeVisible();
  await expect(
    page.getByText("Radio's effective name", { exact: true }),
  ).toBeVisible();
  expect(reads).toEqual([]);
  await page.goto(`/settings/radios/another/activity/${renameId}`);
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(
    page.getByText("Radio's effective name", { exact: true }),
  ).toHaveCount(0);
  expect(reads).toEqual([]);
});

test("returns to the same pending read and cancels only that queued request", async ({
  page,
}) => {
  const mock = await fakeOwner(page, { queued: true });
  let cancellations = 0;
  await page.route(
    `**/api/v1/management/operations/${readId}/cancel`,
    (route) => {
      const key = mock.submissions[0]?.key ?? "";
      const operation = mock.operations.get(key);
      if (!operation) throw new Error("Missing fictional queued receipt");
      expect(route.request().method()).toBe("POST");
      expect(route.request().headers()["idempotency-key"]).toMatch(
        /^[a-f\d-]{36}$/,
      );
      cancellations++;
      const canceled: OwnerOperation = { ...operation, state: "canceled" };
      mock.operations.set(key, canceled);
      return route.fulfill({ json: canceled });
    },
  );
  await page.goto(`${home}/settings/name`);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByText("Waiting for the radio", { exact: true }),
  ).toBeVisible();
  const pending = page.url();
  await page.goBack();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toHaveCount(0);
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    "**/management/operations/by-key/*",
    async (route) => {
      await gate;
      await route.fallback();
    },
    { times: 1 },
  );
  try {
    await page.getByRole("link", { name: "Check last request" }).click();
    await expect(page).toHaveURL(pending);
    await expect(
      page.getByText("Checking the saved receipt…", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Cancel queued request" }),
    ).toHaveCount(0);
  } finally {
    release();
  }
  await page.getByRole("button", { name: "Cancel queued request" }).click();
  await expect(
    page.getByText("Canceled before sending", { exact: true }),
  ).toBeVisible();
  expect(cancellations).toBe(1);
  expect(mock.submissions).toHaveLength(1);
});

test("reads a name without offering a rename that would change the stored radio ID", async ({
  page,
}) => {
  const mock = await fakeOwner(page, { previous: true, legacyId: true });
  await page.goto(home);
  await expect(
    page.getByText("Radio name is read-only", { exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Radio name", exact: true }).click();
  const explanation = page.getByText(
    "You can read this name. The radio’s firmware would also change its stored ID during a rename.",
    { exact: true },
  );
  await expect(explanation).toBeVisible();
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Review changes" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await expect(explanation).toBeVisible();
  await page.getByRole("link", { name: "Back to radio name" }).click();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toBeEnabled();
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  expect(mock.previewCount()).toBe(0);
  expect(mock.submissions.map((item) => item.action)).toEqual(["read"]);
});

test("expires an open review when the last reading reaches five minutes", async ({
  page,
}) => {
  await page.clock.install();
  const mock = await fakeOwner(page, { previous: true });
  await page.goto(`${home}/settings/name`);
  await page.getByLabel("Long name", { exact: true }).fill("New Meadow");
  await page.getByRole("button", { name: "Review changes" }).click();
  const review = page.getByRole("dialog", { name: "Change the radio name?" });
  await expect(review).toContainText("Settings read");
  await expect(review).toContainText("Meshtastic · field");
  await page.clock.fastForward(301_000);
  await expect(review).toHaveCount(0);
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  await expect(
    page.getByText(
      "Read the name again before editing. A change needs a reading from the last five minutes.",
      { exact: true },
    ),
  ).toBeVisible();
  expect(mock.submissions).toHaveLength(0);
});

test("checks an uncertain receipt without repeating the change after sign-in", async ({
  page,
}) => {
  await allowReauthentication(page);
  const mock = await fakeOwner(page);
  let reads = 0;
  const ended = new Date().toISOString();
  const operation: OwnerOperation = {
    id: renameId,
    target_id: radio.id,
    source_id: source,
    action: "rename",
    state: "unknown",
    code: "owner_exchange_interrupted",
    snapshot: null,
    created_at: ended,
    expires_at: ended,
  };
  await page.route(`**/api/v1/management/operations/${renameId}`, (route) => {
    reads++;
    return reads === 1
      ? route.fulfill({
          status: 401,
          json: { code: "authentication_required", detail: "Sign in again." },
        })
      : route.fulfill({ json: operation });
  });
  await page.goto(`${home}/activity/${renameId}`);
  await reauthenticate(page);
  await expect(
    page.getByText("Outcome unknown", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(
      "The request may have reached the radio. Read its name to check before starting another change.",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Apply|Cancel queued/ }),
  ).toHaveCount(0);
  expect(mock.submissions).toEqual([]);
});

test("checks the operation identity when polling by key before offering cancellation", async ({
  page,
}) => {
  const mock = await fakeOwner(page, { queued: true });
  await page.goto(`${home}/settings/name`);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByRole("button", { name: "Cancel queued request" }),
  ).toBeVisible();
  const key = mock.submissions[0]?.key ?? "";
  const operation = mock.operations.get(key);
  if (!operation) throw new Error("Missing fictional read operation");
  mock.operations.set(key, { ...operation, id: renameId });
  await page.getByRole("button", { name: "Check request" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "could not match this receipt",
  );
  await expect(
    page.getByRole("button", { name: "Cancel queued request" }),
  ).toHaveCount(0);
  expect(mock.submissions).toHaveLength(1);
});

test("keeps a historical radio read-only across navigation and reload until its live details are opened", async ({
  page,
}) => {
  await serve(page, { nodes: [mapRadio(radio.id, radio.name, null)] });
  const mock = await fakeOwner(page, { previous: true });
  const query = new URLSearchParams({
    since: "2026-12-23T12:00:00.000Z",
    until: "2026-12-24T12:00:00.000Z",
    selected_kind: "node",
    selected: radio.id,
  });
  await page.goto(`/map?${query}`);
  await openDetails(
    page.locator("details").filter({
      has: page.getByText("More about this radio", { exact: true }),
    }),
  );
  const manage = page.getByRole("link", { name: /^Manage radio/ });
  await expect(manage).toHaveAttribute("href", `${home}?view=history`);
  await manage.click();
  const name = page.getByRole("link", { name: "Radio name", exact: true });
  await expect(name).toHaveAttribute(
    "href",
    `${home}/settings/name?view=history`,
  );
  const live = page.getByRole("link", { name: "Open live radio details" });
  await expect(live).toHaveAttribute("href", home);
  await expect(
    page.getByRole("link", { name: "Radio name access" }),
  ).toHaveCount(0);
  await name.click();
  await page.reload();
  await expect(live).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toHaveCount(0);
  await live.click();
  await name.click();
  await expect(
    page.getByRole("button", { name: "Read name from radio" }),
  ).toBeEnabled();
  expect(mock.submissions).toEqual([]);
});

test("returns from a refused submission without polling for a receipt", async ({
  page,
}) => {
  const mock = await fakeOwner(page);
  let lookups = 0;
  page.on("request", (request) => {
    if (request.url().includes("/operations/by-key/")) lookups++;
  });
  await page.route(`**${service}/reads`, (route) =>
    route.fulfill({
      status: 409,
      json: {
        code: "transmissions_paused",
        detail: "Sending is paused for this installation.",
      },
    }),
  );
  await page.goto(`${home}/settings/name`);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(page.getByRole("alert")).toHaveText(
    "Sending is paused for this installation.",
  );
  await expect(page.getByRole("button", { name: "Check request" })).toHaveCount(
    0,
  );
  await page.getByRole("link", { name: "Back to radio name" }).click();
  await expect(page.getByLabel("Long name", { exact: true })).toHaveCount(0);
  expect(mock.submissions).toHaveLength(0);
  expect(lookups).toBe(0);
});

test("reviews a changed connection before allowing name access and revokes it offline", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await fakeOwner(page, { available: false });
  let saved: OwnerEnrollment = {
    target_id: radio.id,
    source_id: source,
    source_name: "Cabin USB",
    revision: "first-connection",
    enrolled: false,
    qualified: true,
    reason: null,
  };
  const writes: string[] = [];
  const attempts: OwnerEnrollmentInput[] = [];
  const keys: string[] = [];
  let checks = 0;
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/api/v1/") && request.method() !== "GET")
      writes.push(`${request.method()} ${path}`);
  });
  await page.route(`**${service}/enrollment`, (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      checks++;
      return route.fulfill({ json: saved });
    }
    const body = request.postDataJSON() as OwnerEnrollmentInput;
    attempts.push(body);
    keys.push(request.headers()["idempotency-key"] ?? "");
    if (body.revision !== saved.revision)
      return route.fulfill({
        status: 409,
        json: { code: "owner_enrollment_conflict" },
      });
    saved = {
      ...saved,
      enrolled: body.enabled,
      revision: `change-${attempts.length}`,
    };
    return route.fulfill({ json: saved });
  });
  await page.goto(home);
  const link = page.getByRole("link", {
    name: "Radio name access",
    exact: true,
  });
  await tabTo(link);
  expect(checks).toBe(0);
  await link.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Radio name access for Meadow" }),
  ).toBeVisible();
  await expect(
    page.getByText("Cabin USB (cabin)", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Saving this permission sends no radio command."),
  ).toBeVisible();
  await captureReference(page, "fleet", "name-access-eligible-compact");
  expect(writes).toEqual([]);
  saved = {
    ...saved,
    source_id: "grove",
    source_name: "Grove USB",
    revision: "new-connection",
  };
  const allow = page.getByRole("button", {
    name: "Allow name reads and changes",
  });
  await tabTo(allow);
  await allow.press("Enter");
  await expect(page.getByRole("alert")).toContainText(
    "Review the updated access",
  );
  await expect(
    page.getByText("Grove USB (grove)", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Name access is off.", { exact: true }),
  ).toBeVisible();
  expect(attempts).toEqual([{ enabled: true, revision: "first-connection" }]);
  await allow.press("Enter");
  await expect(
    page.getByText("Name access is on.", { exact: true }),
  ).toBeVisible();
  saved = {
    ...saved,
    qualified: false,
    reason: "owner_connection_unavailable",
    revision: "offline",
  };
  await page.route("**/api/v1/fleet/meadow", (route) =>
    route.fulfill({ status: 404, json: { code: "node_not_found" } }),
  );
  await page.reload();
  await expect(
    page.getByText("The verified local connection is unavailable."),
  ).toBeVisible();
  await expectAccessible(page);
  await captureReference(page, "fleet", "name-access-offline-compact");
  const revoke = page.getByRole("button", { name: "Remove name access" });
  await tabTo(revoke);
  await revoke.press("Enter");
  await expect(
    page.getByText("Name access is off.", { exact: true }),
  ).toBeVisible();
  await expect(revoke.or(allow)).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  expect(attempts).toEqual([
    { enabled: true, revision: "first-connection" },
    { enabled: true, revision: "new-connection" },
    { enabled: false, revision: "offline" },
  ]);
  expect(writes).toEqual(attempts.map(() => `PUT ${service}/enrollment`));
  expect(new Set(keys).size).toBe(3);
  for (const key of keys) expect(key).toMatch(/^[a-f\d-]{36}$/);
});

test("keeps name access read-only for a historical selection and an administrator without radio command access", async ({
  page,
}) => {
  await fakeOwner(page);
  let checks = 0;
  await page.route(`**${service}/enrollment`, (route) => {
    checks++;
    expect(route.request().method()).toBe("GET");
    const access: OwnerEnrollment = {
      target_id: radio.id,
      source_id: source,
      source_name: "Cabin USB",
      revision: "current",
      qualified: true,
      enrolled: false,
      reason: null,
    };
    return route.fulfill({ json: access });
  });
  await page.goto(`${home}/access?view=history`);
  await expect(
    page.getByRole("link", { name: "Open live radio details" }),
  ).toBeVisible();
  expect(checks).toBe(0);
  await withPermissions(page, ["admin", "observe:read"]);
  await page.goto(`${home}/access`);
  await expect(
    page.getByText("Changing this permission requires radio command access."),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Allow name reads and changes" }),
  ).toHaveCount(0);
  expect(checks).toBe(1);
});
