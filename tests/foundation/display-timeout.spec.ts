import { expect, type Page, test } from "@playwright/test";
import type {
  OwnerEnrollment,
  SettingForm,
} from "../../contracts/foundation-client/types.gen";
import { renewedSignIn } from "./fixture-auth";
import {
  fakeSetting,
  home,
  radio,
  service,
  source,
  untested,
} from "./managed-radio";
import {
  captureReference,
  expectAccessible,
  expectReflow,
} from "./page-checks";

const signIn = renewedSignIn();
test.beforeEach(async ({ context, request }) => {
  await signIn(context, request);
});

const choices = [
  { value: 0, label: "Firmware default (10 minutes)" },
  { value: 42, label: "42 seconds" },
  { value: 60, label: "1 minute" },
  { value: 0xffffffff, label: "As long as possible (about 24 days)" },
];
const form: SettingForm = {
  label: "Turn the display off after",
  hint: "A new timeout restarts the radio.",
  saved: "Saved display timeout",
  read: "Read timeout from radio",
  review: "Change the display timeout?",
  effect:
    "The radio restarts to apply the change. It hears and sends nothing until it is back. BunnyUI then reads the timeout again to check it.",
  apply: "Change timeout and restart radio",
  choices,
  recovery: null,
  confirm: null,
};
const fakeDisplay = (
  page: Page,
  options: Parameters<typeof fakeSetting>[3] = {},
) =>
  fakeSetting(
    page,
    "display",
    {
      form,
      reports: 0,
      text: (value) =>
        choices.find((choice) => choice.value === value)?.label ?? "",
    },
    { restarts: true, ...options },
  );

const picker = (page: Page) =>
  page.getByLabel("Turn the display off after", { exact: true });

test("reads the timeout, warns about the restart, and waits for the radio to come back", async ({
  page,
}) => {
  const mock = await fakeDisplay(page);
  await page.goto(home);
  await page
    .getByRole("link", { name: "Display timeout", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Display timeout on Meadow" }),
  ).toBeVisible();
  await expect(
    page.getByText("No saved read", { exact: true }).first(),
  ).toBeVisible();
  await page.getByRole("button", { name: "Read timeout from radio" }).click();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*Firmware default/,
  );
  await page.getByRole("link", { name: "Back to display timeout" }).click();
  await expect(picker(page)).toHaveValue("0");
  await expect(picker(page).locator("option:checked")).toHaveText(
    "Firmware default (10 minutes)",
  );
  const refusal = {
    status: 422,
    code: "display_timeout_unchanged",
    detail: "Choose a different timeout.",
  };
  mock.refusePreviews(refusal);
  await page.getByRole("button", { name: "Review changes" }).click();
  await expect(picker(page)).toHaveAttribute("aria-invalid", "true");
  await expect(picker(page)).toBeFocused();
  await expect(page.getByText(refusal.detail, { exact: true })).toBeVisible();
  mock.refusePreviews(null);
  await picker(page).selectOption({ label: "1 minute" });
  await captureReference(page, "fleet", "display-timeout");
  await page.getByRole("button", { name: "Review changes" }).click();
  const review = page.getByRole("dialog", {
    name: "Change the display timeout?",
  });
  await expect(review).toContainText("The radio restarts to apply the change.");
  await expect(review).toContainText(
    /Current value\s*Firmware default \(10 minutes\)\s*New value\s*1 minute/,
  );
  await captureReference(page, "fleet", "display-timeout-review");
  await review
    .getByRole("button", { name: "Change timeout and restart radio" })
    .click();
  await expect(
    page.getByText("Saved. Waiting for the radio to restart", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Cancel queued request" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Back to display timeout" }),
  ).toHaveCount(0);
  mock.finish("verified", 60);
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".fact-rows")).toContainText(
    /Request\s*Change display timeout/,
  );
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*1 minute/,
  );
  expect(mock.submissions).toMatchObject([
    { action: "reads", body: { source_id: source } },
    {
      action: "changes",
      body: { source_id: source, revision: "after-read", value: 60 },
    },
  ]);
});

test("keeps an unusual saved timeout selectable and reports a value that did not hold", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const mock = await fakeDisplay(page, { saved: 42 });
  await page.goto(`${home}/settings/display`);
  await expect(picker(page)).toHaveValue("42");
  await expect(picker(page).locator("option:checked")).toHaveText("42 seconds");
  await expectReflow(page);
  await expectAccessible(page);
  await captureReference(page, "fleet", "display-timeout-compact");
  await picker(page).selectOption({
    label: "As long as possible (about 24 days)",
  });
  await page.getByRole("button", { name: "Review changes" }).click();
  await page
    .getByRole("button", { name: "Change timeout and restart radio" })
    .click();
  await expect(
    page.getByText("Saved. Waiting for the radio to restart", { exact: true }),
  ).toBeVisible();
  await expectReflow(page);
  await expectAccessible(page);
  mock.finish("rejected", 42, {
    code: "owner_readback_mismatch",
    explanation: "The radio returned different settings than expected.",
  });
  await expect(
    page.getByText("The radio returned different settings than expected.", {
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*42 seconds/,
  );
  await page.getByRole("link", { name: "Back to display timeout" }).click();
  await expect(picker(page)).toHaveValue("42");
  expect(mock.submissions).toMatchObject([
    {
      action: "changes",
      body: { source_id: source, revision: "saved", value: 0xffffffff },
    },
  ]);
});

test("asks for access to this setting alone", async ({ page }) => {
  await fakeDisplay(page);
  const address = `${service}/settings/display/enrollment`;
  let enrolled = false;
  const writes: string[] = [];
  await page.route(`**${address}`, (route) => {
    if (route.request().method() === "PUT") {
      writes.push(new URL(route.request().url()).pathname);
      enrolled = route.request().postDataJSON().enabled;
    }
    const access: OwnerEnrollment = {
      target_id: radio.id,
      source_id: source,
      source_name: "Cabin USB",
      revision: `access-${enrolled}`,
      qualified: true,
      enrolled,
      reason: null,
      explanation: null,
      note: null,
    };
    return route.fulfill({ json: access });
  });
  await page.goto(home);
  await page
    .getByRole("link", { name: "Display timeout access", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Display timeout access for Meadow" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Allow reads and changes" }).click();
  await expect(
    page.getByText("Display timeout access is on.", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Remove access" }).click();
  await expect(
    page.getByText("Display timeout access is off.", { exact: true }),
  ).toBeVisible();
  expect(writes).toEqual([address, address]);
});

test("offers nothing for a radio that BunnyUI has not tested", async ({
  page,
}) => {
  const mock = await fakeDisplay(page, { available: false });
  await page.goto(home);
  await expect(page.getByText(untested, { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: /Display timeout/ })).toHaveCount(
    0,
  );
  await page.goto(`${home}/settings/display`);
  await expect(page.getByText(untested, { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Read timeout from radio" }),
  ).toHaveCount(0);
  expect(mock.submissions).toEqual([]);
});
