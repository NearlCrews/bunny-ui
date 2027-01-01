import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type { Sessions } from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import {
  expectAccessible,
  expectReflow,
  tabTo,
  withPermissions,
} from "./page-checks";
import { leaving } from "./radio-mesh";
import { backLink, openDetails, openSettings } from "./workspace-controls";

let authenticated: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.beforeAll(async ({ request }) => {
  authenticated = await signInFixture(request);
});
test.beforeEach(async ({ context }) => {
  await context.addCookies(authenticated.cookies);
});
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

type Session = Sessions["items"][number];
const browser = (id: string, changes: Partial<Session> = {}): Session => ({
  id,
  created_at: "2026-12-20T10:00:00Z",
  last_seen_at: "2026-12-24T11:55:00Z",
  expires_at: "2099-01-01T00:00:00Z",
  revoked_at: null,
  current: false,
  ...changes,
});

/** Two pages of the list, with one browser that is signed out and one that expired. */
async function withBrowsers(page: Page): Promise<string[]> {
  const removed: string[] = [];
  await page.route("**/api/v1/auth/sessions**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() === "DELETE") {
      removed.push(url.pathname.split("/").at(-1) ?? "");
      return route.fulfill({ status: 204 });
    }
    const second = url.searchParams.has("after");
    const items = second
      ? [browser("this", { current: true })]
      : [
          browser("other"),
          browser("ended", { revoked_at: "2026-12-21T10:00:00Z" }),
          browser("old", { expires_at: "2026-12-22T10:00:00Z" }),
        ];
    await route.fulfill({
      json: {
        items: items.filter((item) => !removed.includes(item.id)),
        next_cursor: second ? null : "more",
      },
    });
  });
  return removed;
}

test("signs out another browser, and never offers it for this one", async ({
  page,
}) => {
  const removed = await withBrowsers(page);
  await page.goto("/settings");
  await openSettings(page, "Account");
  const row = page.getByRole("link", { name: /^Signed-in browsers/ });
  await expect(row).toContainText("2, including this one");
  await expectAccessible(page);
  await row.click();
  await expect(page).toHaveURL(/\/settings\/account\/browsers$/);
  await expect(page.locator("#page-heading")).toBeFocused();
  const rows = page.locator("#main .action-row");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("This browser");
  await expect(rows.first().getByRole("button")).toHaveCount(0);
  await rows
    .nth(1)
    .getByRole("button", { name: /^Sign out/ })
    .click();
  await expect(rows).toHaveCount(1);
  await expect(page.getByText("Signed out.", { exact: true })).toBeVisible();
  await expect(page.locator("#page-heading")).toBeFocused();
  expect(removed).toEqual(["other"]);
  await page.setViewportSize({ width: 320, height: 800 });
  await expectReflow(page);
  await page
    .getByRole("link", { name: /Account/ })
    .first()
    .click();
  await expect(row).toContainText("Only this one");
});

test("says why the browsers are missing, and reads them again", async ({
  page,
}) => {
  await withBrowsers(page);
  let fails = true;
  await page.route("**/api/v1/auth/sessions**", (route) =>
    fails
      ? route.fulfill({
          status: 503,
          json: { code: "storage_unavailable", detail: "Fictional outage." },
        })
      : route.fallback(),
  );
  await page.goto("/settings/account/browsers");
  await expect(page.locator("#main").getByRole("alert")).toContainText(
    "Fictional outage.",
  );
  fails = false;
  await page.getByRole("button", { name: "Try again" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main .action-row")).toHaveCount(2);
  await expect(page.locator("#main").getByRole("alert")).toBeEmpty();
  await expect(page.locator("#page-heading")).toBeFocused();
});

test("shows the once-issued key when its answer arrives after returning to the form", async ({
  page,
}) => {
  const token = `ht_api_${"0123456789abcdef".repeat(2)}`;
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/auth/credentials**", async (route) => {
    if (route.request().method() !== "POST") {
      return route.fulfill({ json: { items: [], next_cursor: null } });
    }
    await held;
    await route.fulfill({
      status: 201,
      json: {
        ...route.request().postDataJSON(),
        id: "key-returned",
        created_at: "2026-12-24T09:00:00Z",
        expires_at: null,
        last_used_at: null,
        revoked_at: null,
        token,
      },
    });
  });
  await page.goto("/settings/access/new");
  await page
    .getByLabel("Name of the key", { exact: true })
    .fill("Fictional display");
  const writing = page.waitForRequest(
    (request) =>
      request.method() === "POST" &&
      request.url().endsWith("/auth/credentials"),
  );
  await page
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  await writing;
  try {
    await backLink(page).click();
    await leaving(page).getByRole("button", { name: "Leave page" }).click();
    await page.getByRole("link", { name: "New API key", exact: true }).click();
    await expect(
      page.getByLabel("Name of the key", { exact: true }),
    ).toHaveValue("");
  } finally {
    release();
  }
  await expect(
    page.getByRole("heading", { name: "Save this key now" }),
  ).toBeVisible();
  await expect(page.getByLabel("Key for Fictional display")).toHaveValue(token);
});

test("dates a distant API key expiry and moves an expired key while the list is open", async ({
  page,
}) => {
  const clock = new Date();
  await page.clock.install({ time: clock });
  const long = new Date(clock.valueOf() + 90 * 86_400_000).toISOString();
  const soon = new Date(clock.valueOf() + 45_000).toISOString();
  const key = (name: string, expiry: string) => ({
    id: name,
    name,
    scopes: ["observe:read"],
    created_at: clock.toISOString(),
    expires_at: expiry,
    last_used_at: null,
    revoked_at: null,
  });
  await page.route("**/api/v1/auth/credentials**", (route) =>
    route.fulfill({
      json: {
        items: [
          key("Fictional long key", long),
          key("Fictional short key", soon),
        ],
        next_cursor: null,
      },
    }),
  );
  await page.route("**/api/v1/auth/audit**", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await page.goto("/settings/access");
  const active = page.getByRole("list", { name: "API keys", exact: true });
  const longKey = active
    .getByRole("listitem")
    .filter({ hasText: "Fictional long key" });
  const calendarDate = await page.evaluate(
    (expiry) =>
      new Intl.DateTimeFormat("en-US", {
        month: "short",
        day: "numeric",
      }).format(new Date(expiry)),
    long,
  );
  await expect(longKey).toContainText(`Ends ${calendarDate}`);
  await expect(
    active.getByRole("button", { name: "Remove key Fictional short key" }),
  ).toBeVisible();
  await page.clock.fastForward(60_000);
  await expect(active).not.toContainText("Fictional short key");
  await openDetails(page.locator("#main details.advanced"));
  const old = page.getByRole("list", { name: "Old API keys", exact: true });
  await expect(old).toContainText(/Fictional short key.*Ended/s);
  await expect(old.getByRole("button", { name: /Remove/ })).toHaveCount(0);
});

test("changes the password with the keyboard, and says what is wrong beside each field", async ({
  page,
}) => {
  await withBrowsers(page);
  const bodies: unknown[] = [];
  let answer = 422;
  await page.route("**/api/v1/auth/password", async (route) => {
    bodies.push(route.request().postDataJSON());
    if (answer === 204) return route.fulfill({ status: 204 });
    if (answer === 0) return route.abort("failed");
    return route.fulfill({
      status: answer,
      json:
        answer === 422
          ? {
              code: "current_password_incorrect",
              detail: "The current password is not correct.",
            }
          : { code: "rate_limited", detail: "Fictional limit." },
    });
  });
  await page.goto("/settings/account/password");
  const current = page.getByLabel("Current password", { exact: true });
  const next = page.getByLabel("New password", { exact: true });
  const save = page.getByRole("button", { name: "Change password" });
  await save.click();
  await expect(current).toBeFocused();
  await current.fill("fictional old one");
  await next.fill("too short");
  await next.press("Enter");
  await expect(next).toBeFocused();
  await expect(next).toHaveAttribute("aria-invalid", "true");
  expect(bodies).toEqual([]);
  await expectAccessible(page);

  await next.fill("fictional new one");
  await tabTo(save);
  await page.keyboard.press("Enter");
  await expect(current).toBeFocused();
  await expect(page.locator("#main")).toContainText(
    "The current password is not correct.",
  );
  // What was typed stays, so only the wrong field needs a correction.
  await expect(next).toHaveValue("fictional new one");
  answer = 429;
  await save.click();
  await expect(page.locator("#main").getByRole("alert")).toContainText(
    "Fictional limit.",
  );
  // The service may have changed it, so the old password must not be sent again.
  answer = 0;
  await save.click();
  await expect(page.locator("#main").getByRole("alert")).toContainText(
    "your password may already have changed",
  );
  await expect(current).toHaveValue("");
  await expect(next).toHaveValue("");
  await current.fill("fictional old one");
  await next.fill("fictional new one");
  answer = 204;
  await save.click();
  await expect(page.getByText(/^Password changed\./)).toBeVisible();
  await expect(current).toHaveValue("");
  await expect(next).toHaveValue("");
  expect(bodies.at(-1)).toEqual({
    current_password: "fictional old one",
    new_password: "fictional new one",
  });
});

test("offers the password and the way out without admin permission", async ({
  page,
}) => {
  let reads = 0;
  await withPermissions(page, ["observe:read"]);
  await page.route("**/api/v1/auth/sessions**", (route) => {
    reads += 1;
    return route.abort();
  });
  await page.goto("/settings/account");
  await expect(page.getByRole("link", { name: /^Password/ })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Sign out", exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/^Signed-in browsers/)).toHaveCount(0);
  await expect(page.locator("#main")).toContainText(fixtureMetadata.username);
  await page.goto("/settings/account/browsers");
  await expect(page.locator("#main")).toContainText(
    "Only an administrator can see the signed-in browsers.",
  );
  await expect(
    page.getByRole("button", { name: "Check access again" }),
  ).toBeVisible();
  expect(reads).toBe(0);
});

test("says who can open the list of plugins", async ({ page }) => {
  let reads = 0;
  await withPermissions(page, ["messages:read"]);
  await page.route("**/api/v1/plugins**", (route) => {
    reads += 1;
    return route.abort();
  });
  await page.goto("/settings/plugins");
  await expect(page.locator("#main")).toContainText(
    "This page needs an account that can see radios and the map.",
  );
  expect(reads).toBe(0);
});
