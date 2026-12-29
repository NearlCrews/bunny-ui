import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";
import type { RuleDetail } from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { SCHEDULED } from "./rules-mock";
import { moveTo, openSettings } from "./workspace-controls";

// The rule that rules.spec.ts enabled is now due.
test("records the scheduled run and its notice, then deletes the rule", async ({
  context,
  page,
  request,
}) => {
  test.setTimeout(100_000);
  await context.addCookies((await signInFixture(request)).cookies);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== fixtureMetadata.origin && url.protocol !== "blob:")
      await route.abort();
    else await route.continue();
  });
  await page.goto("/rules");
  const rule = page
    .getByRole("list", { name: "Your rules", exact: true })
    .getByRole("link", { name: SCHEDULED });
  await expect(rule, "Run rules.spec.ts first").toBeVisible();
  await rule.click();
  const { pathname } = new URL(page.url());
  await page.getByRole("link", { name: /^Activity/ }).click();

  const entry = page.locator(".rule-activity-list > li").last();
  await expect(entry).toContainText(/acted/i, { timeout: 75_000 });
  await expect(entry).toContainText(/show a notice/i);

  await openSettings(page, "Alerts");
  await expect(page.getByRole("list", { name: "Needs a look" })).toContainText(
    "Check the fictional relay",
  );
  await moveTo(page, pathname);

  // A change from another session reaches the open page without a reload.
  const path = `/api/v1${pathname}`;
  const { summary } = (await (await request.get(path)).json()) as RuleDetail;
  const disabled = await request.post(`${path}/disable`, {
    headers: {
      Origin: fixtureMetadata.origin,
      "Idempotency-Key": randomUUID(),
    },
    data: { revision: summary.revision },
  });
  expect(disabled.status()).toBe(200);
  await expect(page.locator(".rule-toggle .metadata")).toHaveText("Off");

  await page.getByRole("button", { name: "Delete rule", exact: true }).click();
  await page
    .getByRole("dialog", { name: `Delete ${SCHEDULED}?` })
    .getByRole("button", { name: "Delete rule", exact: true })
    .click();
  await expect(page).toHaveURL(/\/rules$/);
  await page.unrouteAll({ behavior: "wait" });
});
