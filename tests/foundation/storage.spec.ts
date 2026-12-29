import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  type Request,
  type Route,
  test,
} from "@playwright/test";
import type {
  Identity,
  StorageConfiguration,
  StorageStatus,
  SummaryBucket,
  SummaryPage,
} from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  fixtureMetadata,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectReflow,
} from "./page-checks";
import { leaving, pressCenter, serveOne } from "./radio-mesh";
import { problem } from "./rules-mock";
import {
  openAdvanced,
  openSettings,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";

const GB = 1_073_741_824;
const DAY = "2026-12-22T00:00:00Z";
const NEXT_DAY = "2026-12-23T00:00:00Z";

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

const capture = (page: Page, name: string): Promise<void> =>
  captureReference(page, "storage-reference", name);
const button = (scope: Page | Locator, name: string): Locator =>
  scope.getByRole("button", { name, exact: true });
const field = (scope: Page | Locator, name: string): Locator =>
  scope.getByLabel(name, { exact: true });
const choice = (scope: Locator, name: string | RegExp): Locator =>
  scope.getByRole("radio", { name, exact: typeof name === "string" });
const limitField = (page: Page): Locator => field(page, "Storage limit in GB");
const reserveField = (page: Page): Locator =>
  field(page, "Always keep free on the disk, in GB");
const usage = (page: Page): Locator => page.getByTestId("storage-usage");
const fact = (page: Page, name: string): Locator =>
  page.getByTestId(`storage-${name}`);
const main = (page: Page): Locator => page.locator("#main");

const bucket = (changes: Partial<SummaryBucket> = {}): SummaryBucket => ({
  since: DAY,
  until: NEXT_DAY,
  state: "final",
  completeness: "complete",
  current: true,
  computed_at: "2026-12-23T00:10:00Z",
  finalized_at: "2026-12-23T01:00:00Z",
  late_changes: 0,
  ...changes,
});

const summary = (
  source = "fictional-source-alpha",
  changes: Partial<SummaryPage> = {},
): SummaryPage => ({
  cursor: "fictional-summary-cursor-1",
  interpretation_version: 1,
  family: "receptions",
  grain: "daily",
  scope: null,
  range: { since: "2026-12-17T00:00:00Z", until: "2026-12-24T00:00:00Z" },
  dimensions: ["source_id"],
  measures: [{ name: "receptions", combination: "sum", additive: true }],
  items: [
    {
      bucket_start: DAY,
      dimensions: { source_id: source },
      measures: { receptions: 42 },
    },
  ],
  buckets: [bucket()],
  next_cursor: null,
  changed_since_start: false,
  note: "Fictional summary.",
  ...changes,
});

/** A small storage service in the page's network layer. */
class StorageService {
  policy: StorageConfiguration = {
    revision: 3,
    limit_bytes: 20 * GB,
    minimum_free_bytes: GB,
    detail_days: 90,
  };
  status: Omit<StorageStatus, "policy"> = {
    pressure: {
      stage: "normal",
      retain_raw: true,
      retain_duplicate_detail: true,
      retain_optional_telemetry: true,
      retain_detail: true,
      free_space_known: true,
    },
    usage: {
      measured_at: "2026-12-23T12:00:00Z",
      database_bytes: 4 * GB,
      wal_bytes: GB / 4,
      free_bytes: 48 * GB,
    },
    detail_floor: null,
    summary_final_since: "2026-09-24T00:00:00Z",
    summary_final_until: NEXT_DAY,
    pending_rollups: 0,
    last_maintenance_at: "2026-12-23T11:30:00Z",
    maintenance_state: "idle",
    note: "Fictional storage.",
    growth_bytes_per_day: GB / 4,
    projected_days_remaining: 60.5,
  };
  /** Every request to change the limits, in order. */
  saves: Array<{ key: string; body: StorageConfiguration }> = [];
  /** Answers a request in another way. It returns true when it did. */
  onsave: (route: Route) => Promise<boolean> = async () => false;
  onstatus: (route: Route) => Promise<boolean> = async () => false;
  /** Every read of the history, with its answer. */
  queries: URL[] = [];
  history: (url: URL) => SummaryPage | null = () => summary();

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/storage/status", async (route) => {
      if (await this.onstatus(route)) return;
      await route.fulfill({ json: { ...this.status, policy: this.policy } });
    });
    await page.route("**/api/v1/storage/policy", async (route) => {
      if (route.request().method() === "PATCH") {
        const body = route.request().postDataJSON();
        this.saves.push({
          key: route.request().headers()["idempotency-key"] ?? "",
          body,
        });
        if (await this.onsave(route)) return;
        this.policy = { ...this.policy, ...body, revision: body.revision + 1 };
      }
      await route.fulfill({ json: this.policy });
    });
    await page.route("**/api/v1/statistics/**", async (route) => {
      const url = new URL(route.request().url());
      this.queries.push(url);
      const answer = this.history(url);
      if (answer) await route.fulfill({ json: answer });
      else await problem(route, 503, "unavailable", "Fictional failure.");
    });
  }
}

async function openStorage(page: Page): Promise<StorageService> {
  const service = new StorageService();
  await service.install(page);
  await page.goto("/settings/storage");
  await expect(usage(page)).toBeVisible();
  return service;
}

/** Report the permissions that the callback returns for each identity check. */
async function mockPermissions(
  page: Page,
  permissions: (granted: string[]) => string[],
): Promise<void> {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: permissions(identity.permissions) },
    });
  });
}

/** Record requests to the API paths that start with one of the prefixes. */
function recordRequests(page: Page, ...prefixes: string[]): string[] {
  const requests: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (prefixes.some((prefix) => pathname.startsWith(`/api/v1${prefix}`)))
      requests.push(`${request.method()} ${pathname}`);
  });
  return requests;
}

async function pressEnter(control: Locator): Promise<void> {
  await control.focus();
  await control.page().keyboard.press("Enter");
}

async function expectSmallScreens(page: Page): Promise<void> {
  await page.setViewportSize({ width: 320, height: 800 });
  await expectReflow(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  await expectReflow(page);
}

test("says in one sentence what is used, and saves a new limit without a question", async ({
  page,
}) => {
  const service = await openStorage(page);
  await expect(usage(page)).toHaveText(
    "4.25 GB used. BunnyUI stops growing at 20 GB.",
  );
  await expect(
    page.getByRole("progressbar", { name: "Storage used" }),
  ).toBeVisible();
  // Details, history, and downloads are not read before a person asks.
  await expect(reserveField(page)).not.toBeVisible();
  expect(service.queries).toEqual([]);
  await capture(page, "storage-1440");
  await expectAccessible(page);

  await expect(limitField(page)).toHaveValue("20");
  await limitField(page).fill("0");
  await button(page, "Save").click();
  await expect(limitField(page)).toBeFocused();
  await expect(limitField(page)).toHaveAccessibleDescription(
    /Enter a number greater than 0/,
  );
  await limitField(page).fill("20");
  await expect(limitField(page)).not.toHaveAttribute("aria-invalid", /.*/);
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Already saved.");
  expect(service.saves).toEqual([]);

  // A failed read of the use does not hide that the limit was saved.
  service.onstatus = async (route) => {
    await problem(route, 503, "unavailable", "The disk did not answer.");
    return true;
  };
  await limitField(page).fill("25");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Saved.");
  await expect(main(page)).toContainText("The disk did not answer.");
  await expect(usage(page)).toHaveText(
    "4.25 GB used. BunnyUI stops growing at 25 GB.",
  );
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(service.saves).toEqual([
    {
      key: expect.stringMatching(/^[0-9a-f-]{36}$/),
      body: { revision: 3, limit_bytes: 25 * GB, minimum_free_bytes: GB },
    },
  ]);

  service.onstatus = async () => false;
  await openAdvanced(page);
  await expect(fact(page, "revision")).toHaveText("3");
  await pressEnter(button(page, "Try again"));
  await expect(fact(page, "revision")).toHaveText("4");
  await expect(main(page)).not.toContainText("The disk did not answer.");
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(fact(page, "floor")).toHaveText("None deleted yet");
  await capture(page, "storage-advanced-1440");
  await expectAccessible(page);
  await expectSmallScreens(page);
});

test("asks before a press on the map discards a limit, unless it is saved", async ({
  page,
}) => {
  await serveOne(page);
  const service = await openStorage(page);
  service.onsave = async (route) => {
    await problem(route, 503, "unavailable", "Fictional failure.");
    return true;
  };
  await limitField(page).fill("25");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("could not confirm");
  await pressCenter(page);
  await button(leaving(page), "Cancel").click();
  await expect(limitField(page)).toHaveValue("25");

  service.onsave = async () => false;
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Saved.");
  await pressCenter(page);
  await expect(page).toHaveURL(/selected=barn/);
  await expect(leaving(page)).toBeHidden();
});

test("asks nothing after one form saved both limits", async ({ page }) => {
  await serveOne(page);
  const service = await openStorage(page);
  await openAdvanced(page);
  await reserveField(page).fill("2");
  await limitField(page).fill("25");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Saved.");
  expect(service.saves[0]?.body).toMatchObject({
    limit_bytes: 25 * GB,
    minimum_free_bytes: 2 * GB,
  });
  await pressCenter(page);
  await expect(page).toHaveURL(/selected=barn/);
  await expect(leaving(page)).toBeHidden();
});

test("keeps unknown values unknown, and asks only before recording would stop", async ({
  page,
}) => {
  const service = new StorageService();
  const measured = service.status;
  service.status = {
    ...measured,
    pressure: {
      ...measured.pressure,
      stage: "unknown",
      free_space_known: false,
    },
    usage: null,
    summary_final_since: null,
    summary_final_until: null,
    last_maintenance_at: null,
    maintenance_state: "unknown",
    growth_bytes_per_day: null,
    projected_days_remaining: null,
  };
  await service.install(page);
  await page.goto("/settings/storage");
  await expect(usage(page)).toContainText("could not measure how much it uses");
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await openAdvanced(page);
  for (const name of ["database", "free"])
    await expect(fact(page, name)).toHaveText("Not measured");
  for (const name of ["growth", "days"])
    await expect(fact(page, name)).toHaveText("Too early to tell");
  await expect(fact(page, "final")).toHaveText("None yet");
  // Without a measurement, BunnyUI does not predict what a limit would do.
  await limitField(page).fill("0.5");
  await expect(limitField(page)).toHaveAccessibleDescription(/after 90 days/);

  service.status = {
    ...measured,
    pressure: {
      stage: "detail_limited",
      retain_raw: false,
      retain_duplicate_detail: false,
      retain_optional_telemetry: false,
      retain_detail: true,
      free_space_known: true,
    },
    usage: {
      measured_at: "2026-12-23T12:05:00Z",
      database_bytes: 8 * GB,
      wal_bytes: GB,
      free_bytes: 3 * GB,
    },
    detail_floor: "2026-09-24T00:00:00Z",
  };
  await page.reload();
  await expect(main(page)).toContainText("BunnyUI keeps less than usual");
  await openAdvanced(page);
  await expect(fact(page, "floor")).toHaveText("2026-09-23 20:00:00 EDT");
  await page.setViewportSize({ width: 320, height: 800 });
  await capture(page, "storage-limited-320");
  await page.setViewportSize({ width: 1440, height: 1000 });

  await limitField(page).fill("6");
  await button(page, "Save").click();
  const dialog = page.getByRole("dialog", {
    name: "Stop recording new reports?",
  });
  await expect(dialog).toContainText(
    "Reports from the last 90 days and all totals stay.",
  );
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect(button(page, "Save")).toBeFocused();
  expect(service.saves).toEqual([]);

  await button(page, "Save").click();
  await button(dialog, "Save and stop recording").click();
  await expect(dialog).not.toBeVisible();
  await expect(usage(page)).toContainText("stops growing at 6 GB");
  expect(service.saves.map(({ body }) => body)).toEqual([
    { revision: 3, limit_bytes: 6 * GB, minimum_free_bytes: GB },
  ]);
});

test("says what a limit would change before it is saved, and accepts no reserve", async ({
  page,
}) => {
  const service = await openStorage(page);
  // 4.25 GB are used, so each limit reaches another step.
  for (const [limit, effect] of [
    ["4.8", /no longer keeps raw packets/],
    ["4.5", /only for a short time/],
    ["4.3", /stops recording new reports/],
    ["10", /after 90 days/],
    ["invalid", /after 90 days/],
    ["4.5", /only for a short time/],
  ] as const) {
    await limitField(page).fill(limit);
    await expect(limitField(page)).toHaveAccessibleDescription(effect);
  }
  await expectAccessible(page);
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Saved.");
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await openAdvanced(page);
  await reserveField(page).fill("none");
  await button(page, "Save both limits").click();
  await expect(reserveField(page)).toBeFocused();
  await expect(reserveField(page)).toHaveAccessibleDescription(
    /Enter 0 or a greater number/,
  );
  await limitField(page).fill("20");
  await reserveField(page).fill("0");
  await button(page, "Save both limits").click();
  await expect(fact(page, "revision")).toHaveText("5");

  await page.reload();
  await openAdvanced(page);
  await expect(reserveField(page)).toHaveValue("0");
  await limitField(page).fill("25");
  await button(page, "Save").click();
  await expect(fact(page, "revision")).toHaveText("6");
  expect(
    service.saves.map(({ body }) => [
      body.limit_bytes / GB,
      body.minimum_free_bytes / GB,
    ]),
  ).toEqual([
    [4.5, 1],
    [20, 0],
    [25, 0],
  ]);
});

test("shows free-space save results beside the submitted form on a phone", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 780 });
  const service = await openStorage(page);
  service.onsave = async (route) => {
    if (service.saves.length > 1) return false;
    await problem(route, 409, "revision_conflict", "Changed elsewhere.");
    return true;
  };
  const advanced = await openAdvanced(page);
  const form = advanced.locator("form").filter({ has: reserveField(page) });
  await button(form, "Save both limits").click();
  await expect(form.getByRole("status")).toHaveText("Already saved.");
  await reserveField(page).fill("2");
  await button(form, "Save both limits").click();
  const error = form.getByRole("alert");
  await expect(error).toContainText("Someone else changed these limits.");
  await expect(error).toBeInViewport();
  await expect(page.getByText(/Someone else changed these limits/)).toHaveCount(
    1,
  );
  await button(form, "Save both limits").click();
  await expect(form.getByRole("status")).toHaveText("Saved.");
  await expect(page.getByText("Saved.", { exact: true })).toHaveCount(1);
});

test("repeats a save whose answer was lost, and keeps the text when somebody else saved first", async ({
  page,
}) => {
  const service = await openStorage(page);
  service.onsave = async (route) => {
    if (service.saves.length === 1) await route.abort("failed");
    else if (service.saves.length === 2) {
      service.policy = {
        ...service.policy,
        revision: 7,
        limit_bytes: 30 * GB,
        minimum_free_bytes: 2 * GB,
      };
      await problem(route, 409, "revision_conflict", "Changed elsewhere.");
    } else return false;
    return true;
  };
  await limitField(page).fill("24");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("could not confirm");
  await expect(limitField(page)).toHaveValue("24");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("Someone else changed these limits.");
  await expect(usage(page)).toContainText("stops growing at 30 GB");
  await expect(limitField(page)).toHaveValue("24");
  await button(page, "Save").click();
  await expect(usage(page)).toContainText("stops growing at 24 GB");

  const [first, second, third] = service.saves;
  expect(first?.key).toMatch(/^[0-9a-f-]{36}$/);
  expect(second).toEqual(first);
  expect(third?.key).not.toBe(first?.key);
  expect(third?.body).toMatchObject({ revision: 7, limit_bytes: 24 * GB });
});

test("keeps the text through an expired session and the loss of admin access", async ({
  page,
}) => {
  await allowReauthentication(page);
  let admin = true;
  await mockPermissions(page, (granted) =>
    admin ? granted : ["observe:read"],
  );
  const service = await openStorage(page);
  const privileged = recordRequests(page, "/storage/policy", "/exports/");
  const checks = recordRequests(page, "/auth/me");
  const open = new Set<Request>();
  page.on("request", (request) => {
    if (request.url().endsWith("/api/v1/auth/me")) open.add(request);
  });
  page.on("requestfinished", (request) => open.delete(request));
  page.on("requestfailed", (request) => open.delete(request));
  service.onsave = async (route) => {
    if (service.saves.length === 1)
      await problem(route, 401, "authentication_required", "Sign in.");
    else if (!admin)
      await problem(route, 403, "permission_denied", "Admin is required.");
    else return false;
    return true;
  };
  await openAdvanced(page);
  const history = page.getByTestId("history-statistics");
  await expect(history).toContainText("fictional-source-alpha");
  await limitField(page).fill("18");
  await button(page, "Save").click();
  await reauthenticate(page);
  await expect(limitField(page)).toHaveValue("18");

  admin = false;
  await button(page, "Save").click();
  const lost = page.getByText("Your account can no longer change storage");
  await expect(lost).toBeVisible();
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(limitField(page)).toHaveCount(0);
  await expect(reserveField(page)).toHaveCount(0);
  await expect(page.getByTestId("storage-exports")).toHaveCount(0);
  await expect(history).toContainText("fictional-source-alpha");
  // The save after the sign-in was the same request.
  expect(service.saves).toHaveLength(2);
  expect(service.saves[1]).toEqual(service.saves[0]);

  const before = privileged.length;
  const asked = checks.length;
  await button(page, "Check access again").click();
  await expect.poll(() => checks.length).toBeGreaterThan(asked);
  // An answer that is still on its way would see the access that returns below.
  await expect.poll(() => open.size).toBe(0);
  await expect(lost).toBeVisible();
  await expect(fact(page, "revision")).toHaveText("3");
  expect(privileged).toHaveLength(before);

  admin = true;
  await button(page, "Check access again").click();
  await expect(limitField(page)).toHaveValue("18");
  await expect(lost).toHaveCount(0);
  await expect(page.getByTestId("storage-exports")).toBeVisible();
});

test("shows an observer the use and the history, and requests nothing else", async ({
  page,
}) => {
  await mockPermissions(page, () => ["observe:read"]);
  await stopLiveUpdates(page);
  await new StorageService().install(page);
  const privileged = recordRequests(page, "/storage/policy", "/exports/");
  await page.goto("/sources");
  await openSettings(page, "Storage");
  await expect(usage(page)).toContainText("4.25 GB used.");
  await expect(main(page)).toContainText(
    "Only an administrator can change the limits and download a copy.",
  );
  await expect(limitField(page)).toHaveCount(0);
  await expect(button(page, "Choose a download")).toHaveCount(0);
  await openAdvanced(page);
  await expect(page.getByTestId("history-statistics")).toContainText(
    "fictional-source-alpha",
  );
  await expect(page.getByTestId("storage-exports")).toHaveCount(0);
  await refreshObservations(page);
  await expect(page.getByTestId("storage-details")).toBeVisible();
  expect(privileged).toEqual([]);
  await expectAccessible(page);
  await expectSmallScreens(page);
});

test("lets an admin without observe:read change the limits, and reads nothing else", async ({
  page,
}) => {
  await mockPermissions(page, () => ["admin"]);
  await new StorageService().install(page);
  const observed = recordRequests(
    page,
    "/storage/status",
    "/statistics/",
    "/exports/",
  );
  await page.goto("/settings/storage");
  await expect(usage(page)).toHaveText("BunnyUI stops growing at 20 GB.");
  await expect(main(page)).toContainText(
    "Your account cannot see the used space",
  );
  await openAdvanced(page);
  await expect(reserveField(page)).toBeVisible();
  for (const name of ["details", "exports"])
    await expect(page.getByTestId(`storage-${name}`)).toHaveCount(0);
  await expect(page.getByTestId("history-statistics")).toHaveCount(0);
  await limitField(page).fill("30");
  await button(page, "Save").click();
  await expect(usage(page)).toHaveText("BunnyUI stops growing at 30 GB.");
  expect(observed).toEqual([]);
});

test("denies the storage page without observe:read or admin", async ({
  page,
}) => {
  await mockPermissions(page, () => ["messages:read"]);
  const requests = recordRequests(
    page,
    "/storage/",
    "/statistics/",
    "/exports/",
  );
  await page.goto("/settings/storage");
  await expect(
    page.getByText("Permission denied", { exact: true }),
  ).toBeVisible();
  expect(requests).toEqual([]);
});

test("keeps the keyboard position when a pressed control goes away or waits", async ({
  page,
}) => {
  const service = await openStorage(page);
  let release: () => void = () => undefined;
  const heading = page.locator("#page-heading");

  await pressEnter(button(page, "Choose a download"));
  await expect(
    page.getByRole("heading", { name: "Download a copy", exact: true }),
  ).toBeFocused();

  // The dialog closes while the save still runs.
  service.onsave = async () => {
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    return false;
  };
  await limitField(page).fill("4.3");
  await pressEnter(button(page, "Save"));
  const dialog = page.getByRole("dialog");
  await pressEnter(button(dialog, "Save and stop recording"));
  await expect(dialog).toHaveCount(0);
  await expect.poll(() => service.saves.length).toBe(1);
  await expect(heading).toBeFocused();
  // A field that the person moved to keeps the focus when the save ends.
  await limitField(page).focus();
  release();
  await expect(main(page)).toContainText("Saved.");
  await expect(limitField(page)).toBeFocused();

  const history = page.getByTestId("history-statistics");
  service.history = () => null;
  await pressEnter(button(history, "Show"));
  await expect(history).toContainText("Fictional failure.");
  await expect(button(history, "Show")).toBeFocused();
  service.history = () => summary("fictional-source-beta");
  await pressEnter(button(history, "Try again"));
  await expect(history).toContainText("fictional-source-beta");
  await expect(
    history.getByRole("heading", { name: "History", exact: true }),
  ).toBeFocused();
});

test("says which totals can still change, and explains every choice", async ({
  page,
}) => {
  const service = new StorageService();
  service.history = () =>
    summary(undefined, { buckets: [bucket({ late_changes: 3 })] });
  await service.install(page);
  await page.goto("/settings/storage");
  await openAdvanced(page);
  const history = page.getByTestId("history-statistics");
  const rows = history.getByRole("region", { name: "History", exact: true });
  await expect(rows).toContainText("Final, with late changes, complete");
  await expect(
    history.getByRole("region", { name: "How complete each time is" }),
  ).toContainText("Final, with late changes");
  await expect(history.getByTestId("history-uncertain")).toBeVisible();
  await expect(history).toContainText("It is not zero.");

  await field(history, "What").selectOption("active_nodes");
  await expect(field(history, "What")).toHaveAccessibleDescription(
    /Do not add these numbers up/,
  );
  await field(history, "First day (UTC)").fill("");
  await button(history, "Show").click();
  await expect(field(history, "First day (UTC)")).toBeFocused();
  await expect(field(history, "First day (UTC)")).toHaveAccessibleDescription(
    /Choose a day/,
  );
  await field(history, "First day (UTC)").fill("2026-12-20");
  await field(history, "Last day (UTC)").fill("2026-12-19");
  await button(history, "Show").click();
  await expect(field(history, "Last day (UTC)")).toBeFocused();
  expect(service.queries).toHaveLength(1);
});

test("clears only what the expired session caused, and repeats no download", async ({
  page,
}) => {
  await allowReauthentication(page);
  const service = await openStorage(page);
  service.onsave = async (route) => {
    if (service.saves.length > 1) return false;
    await route.abort("failed");
    return true;
  };
  const expired = (route: Route): Promise<void> =>
    problem(route, 401, "authentication_required", "Sign in to continue.");
  let pages = 0;
  service.history = (url) =>
    summary(undefined, {
      next_cursor: url.searchParams.has("page_cursor") ? null : "page-2",
    });
  await page.route("**/api/v1/statistics/**page_cursor=*", async (route) => {
    pages += 1;
    if (pages === 1) await expired(route);
    else await route.fallback();
  });
  let downloads = 0;
  await page.route("**/api/v1/exports/**", async (route) => {
    downloads += 1;
    if (downloads === 1) await expired(route);
    else await route.fulfill({ contentType: "text/csv", body: "id\na\n" });
  });

  await limitField(page).fill("24");
  await button(page, "Save").click();
  await expect(main(page)).toContainText("could not confirm");
  await openAdvanced(page);
  const history = page.getByTestId("history-statistics");
  const exportsPart = page.getByTestId("storage-exports");
  await button(history, "Show more rows").click();
  await reauthenticate(page);
  await expect(history).not.toContainText("Sign in to continue.");
  await button(exportsPart, "Download").click();
  await reauthenticate(page);
  await expect(exportsPart).not.toContainText("Sign in to continue.");
  expect(downloads).toBe(1);

  // The lost answer of the save has another cause.
  await expect(main(page)).toContainText("could not confirm");
  await button(page, "Save").click();
  await expect(fact(page, "revision")).toHaveText("4");
  expect(service.saves[1]).toEqual(service.saves[0]);
  await button(history, "Show more rows").click();
  await expect(button(history, "Show more rows")).toHaveCount(0);
  const saved = page.waitForEvent("download");
  await button(exportsPart, "Download").click();
  expect((await saved).suggestedFilename()).toBe("bunny-ui-nodes.csv");
});

test("discards an active download when any choice changes", async ({
  page,
}) => {
  // Hide the abort signal from fetch, so each superseded response still
  // arrives and the application has to discard it.
  await page.addInitScript(() => {
    const signals: AbortSignal[] = [];
    Object.assign(globalThis, { exportSignals: signals });
    const original = globalThis.fetch.bind(globalThis);
    globalThis.fetch = (input, init) => {
      if (typeof input !== "string" || !input.includes("/api/v1/exports/"))
        return original(input, init);
      if (init?.signal) signals.push(init.signal);
      return original(input, { ...init, signal: undefined });
    };
  });
  let holding = true;
  let release: () => void = () => undefined;
  const requests: string[] = [];
  let answered = 0;
  await page.route("**/api/v1/exports/**", async (route) => {
    const url = new URL(route.request().url());
    requests.push(`${url.pathname}${url.search}`);
    if (holding)
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    await route.fulfill({
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        ...(url.searchParams.has("page_cursor")
          ? {}
          : { "X-Next-Cursor": `${url.pathname.split("/").at(-1)}-page-2` }),
      },
      body: "id\nfixture-a\n",
    });
    answered += 1;
  });
  const downloads: string[] = [];
  page.on("download", (download) => {
    downloads.push(download.suggestedFilename());
  });

  await openStorage(page);
  await openAdvanced(page);
  const part = page.getByTestId("storage-exports");
  const history = page.getByTestId("history-statistics");
  await choice(part, /^Packets/).check();
  await field(part, "First day (UTC)").fill("2026-12-10");
  await field(part, "Last day (UTC)").fill("2026-12-19");
  const download = part.locator("button[type='submit']");
  const result = part.getByTestId("storage-export-result");
  const edits: Array<() => Promise<unknown>> = [
    () => choice(part, /NDJSON/).check(),
    () => field(part, "First day (UTC)").fill("2026-12-11"),
    () => field(part, "Last day (UTC)").fill("2026-12-20"),
    () => choice(part, /^History/).check(),
    // The history on the screen is what this file would hold.
    async () => {
      await field(history, "First day (UTC)").fill("2026-12-01");
      await button(history, "Show").click();
    },
    () => choice(part, /^Packets/).check(),
  ];
  for (const [index, edit] of edits.entries()) {
    await download.click();
    await expect.poll(() => requests.length).toBe(index + 1);
    await expect(part).toHaveAttribute("aria-busy", "true");
    await edit();
    await expect(part).toHaveAttribute("aria-busy", "false");
    release();
    await expect.poll(() => answered).toBe(index + 1);
  }
  holding = false;
  expect(
    await page.evaluate(() =>
      (
        globalThis as unknown as { exportSignals: AbortSignal[] }
      ).exportSignals.map((signal) => signal.aborted),
    ),
  ).toEqual(edits.map(() => true));

  // A completed page request orders the assertions after earlier page work.
  expect(
    await page.evaluate(async () => (await fetch("/api/v1/setup/status")).ok),
  ).toBe(true);
  await expect(result).toHaveText("");
  await expect(button(part, "Download the next part")).toHaveCount(0);
  await expect(part.getByRole("alert")).toHaveCount(0);
  expect(downloads).toEqual([]);

  // A download with the last choices continues with its own cursor.
  await choice(part, /\(CSV\)/).check();
  await download.click();
  await expect(result).toContainText("There are more rows.");
  await button(part, "Download the next part").click();
  await expect(result).toContainText("That was the last part.");
  await expect
    .poll(() => downloads)
    .toEqual(["bunny-ui-traffic.csv", "bunny-ui-traffic.csv"]);
  expect(requests.at(-1)).toMatch(
    /^\/api\/v1\/exports\/traffic\?.*page_cursor=traffic-page-2/,
  );
});

test("reads full hours, shows counts that must not be added up, and loads more rows", async ({
  page,
}) => {
  const service = new StorageService();
  const range = {
    since: "2026-12-22T12:00:00Z",
    until: "2026-12-22T14:00:00Z",
  };
  const hours = [
    { since: range.since, until: "2026-12-22T13:00:00Z" },
    { since: "2026-12-22T13:00:00Z", until: range.until },
  ];
  const signal = (index: number, bins: number[], samples: number) =>
    summary(undefined, {
      family: "signal",
      grain: "hourly",
      range,
      measures: [
        { name: "samples", combination: "sum", additive: true },
        { name: "snr_bins", combination: "bins", additive: true },
      ],
      items: [
        {
          bucket_start: hours[index]?.since ?? "",
          dimensions: { source_id: `fictional-rx-${index + 1}` },
          measures: { samples, snr_bins: bins },
        },
      ],
      buckets: [bucket(hours[index])],
      next_cursor: index ? null : "signal-page-2",
      changed_since_start: index === 1,
    });
  service.history = (url) => {
    if (url.pathname.endsWith("/active_nodes"))
      return summary(undefined, {
        family: "active_nodes",
        grain: "hourly",
        range,
        measures: [{ name: "nodes", combination: "distinct", additive: false }],
        items: [],
        buckets: [
          bucket({ ...hours[0], state: "missing", completeness: "incomplete" }),
          bucket({ ...hours[1], state: "provisional", finalized_at: null }),
        ],
      });
    if (!url.pathname.endsWith("/signal")) return summary();
    return url.searchParams.has("page_cursor")
      ? signal(1, [2, 2], 4)
      : signal(0, [1, 4, 5], 13);
  };
  await service.install(page);
  await page.goto("/settings/storage");
  await openAdvanced(page);
  const history = page.getByTestId("history-statistics");
  await expect(history).toContainText("fictional-source-alpha");

  await field(history, "What").selectOption("active_nodes");
  await history.getByRole("radio", { name: "Hour", exact: true }).check();
  await field(history, "From (EST)").fill("2026-12-22T07:30");
  await field(history, "Until (EST)").fill("2026-12-22T09:00");
  await button(history, "Show").click();
  await expect(field(history, "From (EST)")).toBeFocused();
  await expect(field(history, "From (EST)")).toHaveAccessibleDescription(
    /Choose a full hour/,
  );
  expect(service.queries).toHaveLength(1);

  await field(history, "From (EST)").fill("2026-12-22T07:00");
  await button(history, "Show").click();
  await expect(history.getByTestId("history-empty")).toBeVisible();
  await expect(history.getByTestId("history-uncertain")).toContainText(
    "do not mean that the mesh was quiet",
  );
  const states = history.getByRole("region", {
    name: "How complete each time is",
  });
  await expect(states).toContainText("Missing");
  await expect(states).toContainText("Not final yet");
  const distinct = service.queries.at(-1);
  expect(distinct?.pathname).toBe("/api/v1/statistics/active_nodes");
  expect(Object.fromEntries(distinct?.searchParams ?? [])).toMatchObject({
    ...range,
    scope: "all",
  });

  await field(history, "What").selectOption("signal");
  await button(history, "Show").click();
  await expect(history).toContainText("10 binned of 13 samples (3 unknown)");
  expect(service.queries.at(-1)?.searchParams.has("scope")).toBe(false);
  await pressEnter(button(history, "Show more rows"));
  await expect(history).toContainText("fictional-rx-2");
  await expect(history).toContainText("fictional-rx-1");
  await expect(button(history, "Show more rows")).toHaveCount(0);
  await expect(history.getByRole("heading", { name: /^Signal/ })).toBeFocused();
  await expect(history).toContainText("New data arrived");

  await button(history, "Show").click();
  await expect(history).not.toContainText("fictional-rx-2");
  await expect(history).toContainText("fictional-rx-1");
  await expectAccessible(page);
  await expectSmallScreens(page);
});

test("continues the shown rows after a later choice failed, and downloads what is shown", async ({
  page,
}) => {
  const service = new StorageService();
  let works = false;
  service.history = (url) => {
    if (url.pathname.endsWith("/signal"))
      return works ? summary("fictional-signal", { family: "signal" }) : null;
    return url.searchParams.has("page_cursor")
      ? summary("fictional-second-page")
      : summary("fictional-first-page", { next_cursor: "page-2" });
  };
  const files: URL[] = [];
  await page.route("**/api/v1/exports/**", async (route) => {
    files.push(new URL(route.request().url()));
    await route.fulfill({ contentType: "text/csv", body: "id\na\n" });
  });
  await service.install(page);
  await page.goto("/settings/storage");
  await openAdvanced(page);
  const history = page.getByTestId("history-statistics");
  const part = page.getByTestId("storage-exports");
  await expect(history).toContainText("fictional-first-page");
  const [first] = service.queries;

  await field(history, "What").selectOption("signal");
  await button(history, "Show").click();
  await expect(history).toContainText("The history could not be read");
  const failed = service.queries.at(-1);
  await expect(history).toContainText("fictional-first-page");
  await choice(part, /^History/).check();
  await button(part, "Download").click();
  await expect
    .poll(() => files.at(-1)?.searchParams.get("family"))
    .toBe("receptions");

  await button(history, "Show more rows").click();
  await expect(history).toContainText("fictional-second-page");
  await expect(history).toContainText("fictional-first-page");
  expect(service.queries.at(-1)?.href).toBe(
    `${first?.href}&page_cursor=page-2`,
  );

  works = true;
  await button(history, "Try again").click();
  await expect(history).toContainText("fictional-signal");
  await expect(history).not.toContainText("fictional-first-page");
  expect(service.queries.at(-1)?.href).toBe(failed?.href);
  await button(part, "Download").click();
  await expect
    .poll(() => files.at(-1)?.searchParams.get("family"))
    .toBe("signal");
});

test("downloads a long list in parts, with the keyboard, as CSV or NDJSON", async ({
  page,
}) => {
  const requests: URL[] = [];
  await page.route("**/api/v1/exports/**", async (route) => {
    const url = new URL(route.request().url());
    requests.push(url);
    const kind = url.pathname.split("/").at(-1);
    const format = url.searchParams.get("format");
    const more = kind === "traffic" && !url.searchParams.has("page_cursor");
    await route.fulfill({
      headers: {
        "Content-Type":
          format === "csv"
            ? "text/csv; charset=utf-8"
            : "application/x-ndjson; charset=utf-8",
        "Content-Disposition": `attachment; filename="bunny-ui-${kind}.${format}"`,
        ...(more
          ? {
              "X-Next-Cursor": "traffic-page-2",
              "X-Changed-Since-Start": "true",
            }
          : {}),
      },
      body: format === "csv" ? "id\n101\n" : '{"packets":12}\n',
    });
  });
  const service = new StorageService();
  service.history = () => summary(undefined, { family: "packets" });
  await service.install(page);
  await page.goto("/settings/storage");
  await button(page, "Choose a download").click();
  const part = page.getByTestId("storage-exports");
  await expect(part).toContainText(
    "A file never contains messages, places, raw packets, or keys.",
  );
  await choice(part, /^Packets/).check();
  const result = part.getByTestId("storage-export-result");
  let file = page.waitForEvent("download");
  await pressEnter(button(part, "Download"));
  expect((await file).suggestedFilename()).toBe("bunny-ui-traffic.csv");
  await expect(result).toContainText("There are more rows.");
  await expect(result).toContainText("New data arrived in between.");

  file = page.waitForEvent("download");
  await pressEnter(button(part, "Download the next part"));
  expect((await file).suggestedFilename()).toBe("bunny-ui-traffic.csv");
  await expect(result).toContainText("That was the last part.");
  await expect(button(part, "Download the next part")).toHaveCount(0);
  await expect(
    part.getByRole("heading", { name: "Download a copy", exact: true }),
  ).toBeFocused();
  expect(requests[1]?.searchParams.get("page_cursor")).toBe("traffic-page-2");

  // The history is downloaded as it is shown, for all networks at once.
  const history = page.getByTestId("history-statistics");
  await field(history, "What").selectOption("packets");
  await button(history, "Show").click();
  await choice(part, /^History/).check();
  await choice(part, /NDJSON/).check();
  file = page.waitForEvent("download");
  await button(part, "Download").click();
  expect((await file).suggestedFilename()).toBe("bunny-ui-summary.ndjson");
  expect(Object.fromEntries(requests[2]?.searchParams ?? [])).toMatchObject({
    format: "ndjson",
    family: "packets",
    grain: "daily",
    scope: "all",
  });
  await expectAccessible(page);
  await expectSmallScreens(page);
});

test("says that the list of connections is not complete", async ({ page }) => {
  await stopLiveUpdates(page);
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const snapshot = await response.json();
    await route.fulfill({
      json: {
        ...snapshot,
        fixture: false,
        nodes: [],
        links: [],
        sources: [
          {
            id: "fictional-partial-source",
            name: "Fictional partial source",
            protocol: "meshtastic",
            state: "connected",
            capabilities: ["observe:read"],
          },
        ],
        bounds: {
          node_limit: 5000,
          source_limit: 5000,
          link_limit: 5000,
          total_nodes: 0,
          total_sources: 5001,
          total_links: 0,
          nodes_truncated: false,
          sources_truncated: true,
          links_truncated: false,
        },
      },
    });
  });
  await page.goto("/settings");
  await expect(page.locator('#main .link-row[href="/sources"]')).toContainText(
    "Some connections are not listed",
  );
  await openSettings(page, "Connections");
  await expect(main(page)).toContainText(
    "BunnyUI shows the state of 1 of 5001 connections here.",
  );
  await expectAccessible(page);
});
