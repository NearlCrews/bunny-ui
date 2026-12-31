import { expect, type Page, test } from "@playwright/test";
import type {
  OwnerEnrollment,
  OwnerEnrollmentInput,
  OwnerOperation,
  SettingForm,
} from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  reauthenticate,
  renewedSignIn,
} from "./fixture-auth";
import {
  changeId,
  fakeSetting,
  home,
  radio,
  readId,
  service,
  source,
  untested,
} from "./managed-radio";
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

const form: SettingForm = {
  label: "Long name",
  hint: "Use up to 24 UTF-8 bytes. Some letters take more than one byte.",
  saved: "Saved long name",
  read: "Read name from radio",
  review: "Change the radio name?",
  effect:
    "BunnyUI reads the name back to check the change. The radio then restarts, and it may announce its new name to the mesh.",
  apply: "Apply name change",
  choices: [],
  recovery: null,
  confirm: null,
};
const access = `${service}/settings/name/enrollment`;
const fakeName = (
  page: Page,
  options: Parameters<typeof fakeSetting>[3] & { previous?: boolean } = {},
) =>
  fakeSetting(
    page,
    "name",
    { form, reports: radio.name },
    { ...options, saved: options.previous ? radio.name : undefined },
  );

test("reads from one named connection, previews a rename, and checks a lost response by its original key", async ({
  page,
}) => {
  const mock = await fakeName(page, { lost: true });
  await page.goto(home);
  await page.getByRole("link", { name: "Radio name", exact: true }).click();
  await expect(page.getByText("No saved read", { exact: true })).toBeVisible();
  expect(mock.submissions).toEqual([]);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Back to radio name" }).click();
  const input = page.getByLabel("Long name", { exact: true });
  await expect(input).toHaveValue("Meadow");
  const refusal = {
    status: 422,
    code: "invalid_owner_name",
    detail: "Use a name of 1 to 24 UTF-8 bytes without control characters.",
  };
  mock.refusePreviews(refusal);
  await input.fill("🥕".repeat(7));
  await page.getByRole("button", { name: "Review changes" }).click();
  await expect(input).toHaveAttribute("aria-invalid", "true");
  await expect(input).toBeFocused();
  await expect(page.getByText(refusal.detail, { exact: true })).toBeVisible();
  mock.refusePreviews(null);
  await input.fill("Meadow Base");
  await page.getByRole("button", { name: "Review changes" }).click();
  const dialog = page.getByRole("dialog", { name: "Change the radio name?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(dialog).toContainText(
    /Current value\s*Meadow\s*New value\s*Meadow Base/,
  );
  await expect(dialog).toContainText("Cabin USB");
  await captureReference(page, "fleet", "name-review");
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  expect(mock.submissions.map((item) => item.action)).toEqual(["reads"]);
  await page.getByRole("button", { name: "Review changes" }).click();
  await dialog.getByRole("button", { name: "Apply name change" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*Meadow Base/,
  );
  expect(mock.submissions.map((item) => item.action)).toEqual([
    "reads",
    "changes",
  ]);
  expect(mock.submissions[1]?.body).toEqual({
    source_id: source,
    revision: "after-read",
    value: "Meadow Base",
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
  const mock = await fakeName(page, { previous: true });
  await page.goto(`${home}/settings/name`);
  await page.getByLabel("Long name", { exact: true }).fill("New Meadow");
  mock.refusePreviews({
    status: 403,
    code: "permission_denied",
    detail: "Settings access changed.",
  });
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
  const reads = mock.views();
  await page.reload();
  await expect(
    page.getByText("Permission denied", { exact: true }),
  ).toBeVisible();
  expect(mock.views()).toBe(reads);
});

test("keeps an unqualified connection observational", async ({ page }) => {
  const mock = await fakeName(page, { available: false });
  await page.goto(home);
  await expect(
    page.getByText("Observation only", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Radio name", exact: true }),
  ).toHaveCount(0);
  await page.goto(`${home}/settings/name`);
  await expect(page.getByText(untested, { exact: true })).toBeVisible();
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
    id: changeId,
    target_id: radio.id,
    source_id: source,
    setting: "name",
    changes: true,
    action: "rename",
    state: "rejected",
    code: "owner_readback_mismatch",
    explanation: "The radio returned different settings than expected.",
    snapshot: null,
    reading: {
      value: "Radio's effective name",
      text: "Radio's effective name",
      read_at: ended,
      revision: "actual",
      blocked: null,
    },
    created_at: ended,
    expires_at: ended,
  };
  await page.route(`**/api/v1/management/operations/${changeId}`, (route) =>
    route.fulfill({ json: response }),
  );
  await page.goto(`${home}/activity/${changeId}`);
  await expect(
    page.getByRole("status").filter({
      hasText: "The radio returned different settings than expected.",
    }),
  ).toBeVisible();
  await expect(
    page.getByText("Radio's effective name", { exact: true }),
  ).toBeVisible();
  expect(reads).toEqual([]);
  await page.goto(`/settings/radios/another/activity/${changeId}`);
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(
    page.getByText("Radio's effective name", { exact: true }),
  ).toHaveCount(0);
  expect(reads).toEqual([]);
});

test("returns to the same pending read and cancels only that queued request", async ({
  page,
}) => {
  const mock = await fakeName(page, { queued: true });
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
  const blocked =
    "You can read this name. The radio's firmware would also change its stored ID during a rename.";
  const mock = await fakeName(page, { previous: true, blocked });
  await page.goto(home);
  await page.getByRole("link", { name: "Radio name", exact: true }).click();
  const explanation = page.getByText(blocked, { exact: true });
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
  expect(mock.previews).toEqual([]);
  expect(mock.submissions.map((item) => item.action)).toEqual(["reads"]);
});

test("expires an open review when the last reading reaches five minutes", async ({
  page,
}) => {
  await page.clock.install();
  const mock = await fakeName(page, { previous: true });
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
      "Read this setting again before editing. A change needs a reading from the last five minutes.",
      { exact: true },
    ),
  ).toBeVisible();
  expect(mock.submissions).toHaveLength(0);
});

test("checks an uncertain receipt without repeating the change after sign-in", async ({
  page,
}) => {
  await allowReauthentication(page);
  const mock = await fakeName(page);
  let reads = 0;
  const ended = new Date().toISOString();
  const operation: OwnerOperation = {
    id: changeId,
    target_id: radio.id,
    source_id: source,
    setting: "name",
    changes: true,
    action: "rename",
    state: "unknown",
    code: "owner_exchange_interrupted",
    explanation: "The local connection was interrupted.",
    snapshot: null,
    reading: null,
    created_at: ended,
    expires_at: ended,
  };
  await page.route(`**/api/v1/management/operations/${changeId}`, (route) => {
    reads++;
    return reads === 1
      ? route.fulfill({
          status: 401,
          json: { code: "authentication_required", detail: "Sign in again." },
        })
      : route.fulfill({ json: operation });
  });
  await page.goto(`${home}/activity/${changeId}`);
  await reauthenticate(page);
  await expect(
    page.getByText("Outcome unknown", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(
      "The request may have reached the radio. Read this setting to check before starting another change.",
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
  const mock = await fakeName(page, { queued: true });
  await page.goto(`${home}/settings/name`);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByRole("button", { name: "Cancel queued request" }),
  ).toBeVisible();
  const key = mock.submissions[0]?.key ?? "";
  const operation = mock.operations.get(key);
  if (!operation) throw new Error("Missing fictional read operation");
  mock.operations.set(key, { ...operation, id: changeId });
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
  const mock = await fakeName(page, { previous: true });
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
  const mock = await fakeName(page);
  let lookups = 0;
  page.on("request", (request) => {
    if (request.url().includes("/operations/by-key/")) lookups++;
  });
  await page.route(`**${service}/settings/name/reads`, (route) =>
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
  await fakeName(page);
  let saved: OwnerEnrollment = {
    target_id: radio.id,
    source_id: source,
    source_name: "Cabin USB",
    revision: "first-connection",
    enrolled: false,
    qualified: true,
    reason: null,
    explanation: null,
    note: null,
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
  await page.route(`**${access}`, (route) => {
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
        json: {
          code: "owner_enrollment_conflict",
          detail:
            "The connection or its access changed. Review the updated access before trying again.",
        },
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
    name: "Allow reads and changes",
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
    page.getByText("Radio name access is off.", { exact: true }),
  ).toBeVisible();
  expect(attempts).toEqual([{ enabled: true, revision: "first-connection" }]);
  await allow.press("Enter");
  await expect(
    page.getByText("Radio name access is on.", { exact: true }),
  ).toBeVisible();
  saved = {
    ...saved,
    qualified: false,
    reason: "owner_connection_unavailable",
    explanation: "The verified local connection is unavailable.",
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
  const revoke = page.getByRole("button", { name: "Remove access" });
  await tabTo(revoke);
  await revoke.press("Enter");
  await expect(
    page.getByText("Radio name access is off.", { exact: true }),
  ).toBeVisible();
  await expect(revoke.or(allow)).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  expect(attempts).toEqual([
    { enabled: true, revision: "first-connection" },
    { enabled: true, revision: "new-connection" },
    { enabled: false, revision: "offline" },
  ]);
  expect(writes).toEqual(attempts.map(() => `PUT ${access}`));
  expect(new Set(keys).size).toBe(3);
  for (const key of keys) expect(key).toMatch(/^[a-f\d-]{36}$/);
});

test("keeps name access read-only for a historical selection and an administrator without radio command access", async ({
  page,
}) => {
  await fakeName(page);
  let checks = 0;
  await page.route(`**${access}`, (route) => {
    checks++;
    expect(route.request().method()).toBe("GET");
    const answer: OwnerEnrollment = {
      target_id: radio.id,
      source_id: source,
      source_name: "Cabin USB",
      revision: "current",
      qualified: true,
      enrolled: false,
      reason: null,
      explanation: null,
      note: null,
    };
    return route.fulfill({ json: answer });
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
    page.getByRole("button", { name: "Allow reads and changes" }),
  ).toHaveCount(0);
  expect(checks).toBe(1);
});

test("reads a MeshCore repeater in its own words and offers no change", async ({
  page,
}) => {
  const words = {
    ...form,
    label: "Name",
    hint: "Use up to 31 UTF-8 bytes.",
    saved: "Saved name",
  };
  const blocked = "BunnyUI can only read this setting on this radio.";
  await fakeSetting(
    page,
    "name",
    { form: words, reports: radio.name },
    { saved: "Ridge", blocked },
  );
  await page.route("**/api/v1/fleet/meadow", (route) =>
    route.fulfill({ json: { ...radio, protocol: "meshcore" } }),
  );
  await page.goto(home);
  await page.getByRole("link", { name: "Radio name", exact: true }).click();
  await expect(page.getByText("Saved name", { exact: true })).toBeVisible();
  await expect(page.getByText(blocked)).toBeVisible();
  await expect(page.getByLabel("Name", { exact: true })).toHaveCount(0);
});

test("says what a request does on the mesh before an owner allows a remote name", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const mock = await fakeSetting(page, "remote", {
    form,
    reports: radio.name,
  });
  const note =
    "The connected radio sends each request over the mesh. This radio must already list the connected radio's public key as an administrator, and it can mark the connected radio as a favorite. BunnyUI accepts replies only from the public key that starts with a1b2c3d4.";
  await page.route(`**${service}/settings/remote/enrollment`, async (route) => {
    const enrolled = route.request().method() === "PUT";
    const answer: OwnerEnrollment = {
      target_id: radio.id,
      source_id: source,
      source_name: "Cabin USB",
      revision: "current",
      qualified: true,
      enrolled,
      reason: null,
      explanation: null,
      note,
    };
    await route.fulfill({ json: answer });
  });
  await page.goto(home);
  await page
    .getByRole("link", { name: "Remote name access", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Remote name access for Meadow" }),
  ).toBeVisible();
  await expect(page.getByText(note, { exact: true })).toBeVisible();
  await expectAccessible(page);
  await expectReflow(page);
  await captureReference(page, "fleet", "remote-name-access-compact");
  await page.getByRole("button", { name: "Allow reads and changes" }).click();
  await expect(
    page.getByText("Remote name access is on.", { exact: true }),
  ).toBeVisible();
  expect(mock.submissions).toEqual([]);
  await page.goto(`${home}/settings/remote`);
  await page.getByRole("button", { name: "Read name from radio" }).click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Back to remote name" }).click();
  await expect(page.getByLabel("Long name", { exact: true })).toHaveValue(
    "Meadow",
  );
});
