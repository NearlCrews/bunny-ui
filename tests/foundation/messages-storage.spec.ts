import { expect, type Page, test } from "@playwright/test";
import type { MessageRetention } from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import { captureReference, expectAccessible } from "./page-checks";
import { openDetails } from "./workspace-controls";

const signIn = renewedSignIn();

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === fixtureMetadata.origin
      ? route.continue()
      : route.abort();
  });
});

async function openStorage(
  page: Page,
  initial: MessageRetention,
  rejectWrite = false,
) {
  let setting = initial;
  const writes: unknown[] = [];
  await page.route("**/api/v1/message-retention", (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: setting });
    expect(request.method()).toBe("PUT");
    expect(request.headers()["idempotency-key"]).toMatch(/^[\da-f-]{36}$/);
    const body = request.postDataJSON() as { days: number; revision: number };
    writes.push(body);
    if (rejectWrite)
      return route.fulfill({
        status: 409,
        json: {
          code: "revision_conflict",
          detail:
            "Someone else changed this in the meantime. Reload it before you save.",
        },
      });
    expect(body.revision).toBe(setting.revision);
    setting = { ...setting, days: body.days, revision: body.revision + 1 };
    return route.fulfill({ json: setting });
  });
  await page.goto("/messages");
  const advanced = page.locator("details.advanced").filter({
    has: page.getByText("Advanced: stored messages and older packets", {
      exact: true,
    }),
  });
  await openDetails(advanced);
  const section = page.getByRole("region", { name: "Message text retention" });
  await expect(section).toBeVisible();
  return { section, writes };
}

test("changes the lifetime and confirms before shortening", async ({
  page,
}) => {
  const { section, writes } = await openStorage(page, {
    days: 23,
    revision: 4,
    can_edit: true,
  });
  const days = section.getByRole("combobox", { name: "Keep message text for" });
  const save = section.getByRole("button", {
    name: "Save retention",
    exact: true,
  });
  await expect(days).toHaveValue("23");
  await expect(days.locator("option")).toHaveText([
    "7 days",
    "14 days",
    "23 days",
    "30 days",
    "60 days",
    "90 days",
  ]);

  await days.selectOption("7");
  await save.focus();
  await save.press("Enter");
  const dialog = page.getByRole("dialog", {
    name: "Shorten message text retention?",
  });
  await expect(dialog).toContainText("at least 7 days old");
  await expect(dialog).toContainText("This cannot be undone.");
  expect(writes).toEqual([]);
  const cancel = dialog.getByRole("button", { name: "Cancel", exact: true });
  await expect(cancel).toBeFocused();
  await cancel.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(days).toBeFocused();
  await expect(days).toHaveValue("23");
  expect(writes).toEqual([]);

  await days.selectOption("7");
  await save.click();
  await dialog.getByRole("button", { name: "Shorten retention" }).click();
  await expect(dialog).toBeHidden();
  await expect(section.getByRole("status")).toHaveText(
    "Message text is kept for 7 days.",
  );
  await days.selectOption("60");
  await save.click();
  await expect(section.getByRole("status")).toHaveText(
    "Message text is kept for 60 days.",
  );
  expect(writes).toEqual([
    { days: 7, revision: 4 },
    { days: 60, revision: 5 },
  ]);
});

test("shows the current lifetime to a reader without an edit control", async ({
  page,
}) => {
  const { section } = await openStorage(page, {
    days: 1,
    revision: 2,
    can_edit: false,
  });
  await expect(
    section.getByText("Message text is kept for 1 day."),
  ).toBeVisible();
  await expect(section.getByRole("combobox")).toHaveCount(0);
  await expect(section.getByRole("button")).toHaveCount(0);
});

test("shows a refused update without changing the saved lifetime", async ({
  page,
}) => {
  const { section, writes } = await openStorage(
    page,
    { days: 30, revision: 0, can_edit: true },
    true,
  );
  const days = section.getByRole("combobox", { name: "Keep message text for" });
  await days.selectOption("14");
  await section.getByRole("button", { name: "Save retention" }).click();
  const dialog = page.getByRole("dialog", {
    name: "Shorten message text retention?",
  });
  await dialog.getByRole("button", { name: "Shorten retention" }).click();
  await expect(
    dialog.getByText(
      "Someone else changed this in the meantime. Reload it before you save.",
    ),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(days).toHaveValue("30");
  expect(writes).toEqual([{ days: 14, revision: 0 }]);
});

for (const width of [1440, 768, 320]) {
  test(`retention reflows in both themes at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    const { section } = await openStorage(page, {
      days: 30,
      revision: 0,
      can_edit: true,
    });
    for (const theme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await section.scrollIntoViewIfNeeded();
      await expectAccessible(page, ".message-retention");
      await captureReference(
        page,
        "messages-storage",
        `retention-${width}-${theme}`,
        false,
      );
    }
  });
}
