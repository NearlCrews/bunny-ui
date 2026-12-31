import { expect, type Page, test } from "@playwright/test";
import type {
  DisplayManagement,
  DisplayPreview,
  DisplaySnapshot,
  OwnerEnrollment,
  OwnerManagement,
  OwnerOperation,
} from "../../contracts/foundation-client/types.gen";
import { renewedSignIn } from "./fixture-auth";
import { home, radio, service, source } from "./managed-radio";
import {
  captureReference,
  expectAccessible,
  expectReflow,
} from "./page-checks";

const signIn = renewedSignIn();
test.beforeEach(async ({ context, request }) => {
  await signIn(context, request);
});

const ids = {
  display_read: "0b0a8f0e-57ab-4b26-9f1c-0c4f5a1b2c3d",
  display_change: "1c1b9f1e-68bc-4c37-8a2d-1d5f6b2c3d4e",
};

async function fakeDisplay(
  page: Page,
  options: { offered?: boolean; seconds?: number } = {},
) {
  let snapshot: DisplaySnapshot | null =
    options.seconds === undefined
      ? null
      : {
          seconds: options.seconds,
          revision: "saved",
          read_at: new Date().toISOString(),
        };
  let latest: { key: string; operation: OwnerOperation } | null = null;
  const submissions: { action: string; body: unknown }[] = [];
  const offered = options.offered ?? true;
  const connection = {
    target_id: radio.id,
    source_id: source,
    source_name: "Cabin USB",
  };

  /** Ends the restart with the value that the radio reports afterwards. */
  function finish(
    state: OwnerOperation["state"],
    seconds: number,
    code: string | null = null,
  ): void {
    if (!latest) throw new Error("Missing fictional display request");
    snapshot = {
      seconds,
      revision: "after-restart",
      read_at: new Date().toISOString(),
    };
    latest.operation = { ...latest.operation, state, code, display: snapshot };
  }

  await page.route("**/api/v1/fleet/meadow", (route) =>
    route.fulfill({ json: radio }),
  );
  await page.route("**/api/v1/nodes/meadow/management**", (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(service.length);
    if (!path) {
      const name: OwnerManagement = {
        ...connection,
        available: true,
        display_offered: offered,
        reason: null,
        snapshot: null,
        last_operation_id: null,
      };
      return route.fulfill({ json: name });
    }
    if (path === "/display") {
      const info: DisplayManagement = {
        ...connection,
        available: offered,
        default_seconds: offered ? 600 : null,
        reason: offered ? null : "owner_profile_unqualified",
        snapshot,
        last_operation_id: latest?.operation.id ?? null,
      };
      return route.fulfill({ json: info });
    }
    if (path === "/display/previews") {
      const preview: DisplayPreview = {
        source_id: source,
        target_id: radio.id,
        revision: snapshot?.revision ?? "",
        before: snapshot?.seconds ?? 0,
        after: req.postDataJSON().seconds,
      };
      return route.fulfill({ json: preview });
    }
    if (path.startsWith("/operations/by-key/"))
      return latest && path.endsWith(latest.key)
        ? route.fulfill({ json: latest.operation })
        : route.fulfill({ status: 404, json: { code: "not_found" } });
    if (path === "/display/reads" || path === "/display/changes") {
      const action =
        path === "/display/reads" ? "display_read" : "display_change";
      const key = req.headers()["idempotency-key"] ?? "";
      expect(key).toMatch(/^[a-f\d-]{36}$/);
      submissions.push({ action, body: req.postDataJSON() });
      const created = Date.now();
      latest = {
        key,
        operation: {
          id: ids[action],
          target_id: radio.id,
          source_id: source,
          action,
          state: action === "display_read" ? "queued" : "restarting",
          code: null,
          snapshot: null,
          display: null,
          created_at: new Date(created).toISOString(),
          expires_at: new Date(created + 180_000).toISOString(),
        },
      };
      const queued = { ...latest.operation, state: "queued" as const };
      if (action === "display_read") finish("verified", snapshot?.seconds ?? 0);
      return route.fulfill({ status: 202, json: queued });
    }
    return route.abort();
  });
  return { submissions, finish };
}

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
    page.getByText("No saved timeout", { exact: true }),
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
  await page.getByRole("button", { name: "Review changes" }).click();
  await expect(picker(page)).toHaveAttribute("aria-invalid", "true");
  await expect(picker(page)).toBeFocused();
  await expect(
    page.getByText("Choose a different timeout.", { exact: true }),
  ).toBeVisible();
  await picker(page).selectOption({ label: "1 minute" });
  await captureReference(page, "fleet", "display-timeout");
  await page.getByRole("button", { name: "Review changes" }).click();
  const review = page.getByRole("dialog", {
    name: "Change the display timeout?",
  });
  await expect(review).toContainText("The radio restarts to apply the change.");
  await expect(review).toContainText(
    /Current timeout\s*Firmware default \(10 minutes\)\s*New timeout\s*1 minute/,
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
  expect(mock.submissions).toEqual([
    { action: "display_read", body: { source_id: source } },
    {
      action: "display_change",
      body: { source_id: source, revision: "after-restart", seconds: 60 },
    },
  ]);
});

test("keeps an unusual saved timeout selectable and reports a value that did not hold", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const mock = await fakeDisplay(page, { seconds: 42 });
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
  mock.finish("rejected", 42, "owner_readback_mismatch");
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
  expect(mock.submissions).toEqual([
    {
      action: "display_change",
      body: { source_id: source, revision: "saved", seconds: 0xffffffff },
    },
  ]);
});

test("asks for display access separately from name access", async ({
  page,
}) => {
  await fakeDisplay(page);
  let enrolled = false;
  const writes: string[] = [];
  await page.route(`**${service}/display/enrollment`, (route) => {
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
    };
    return route.fulfill({ json: access });
  });
  await page.goto(home);
  await expect(
    page.getByRole("link", { name: "Radio name access", exact: true }),
  ).toBeVisible();
  await page
    .getByRole("link", { name: "Display timeout access", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Display timeout access for Meadow" }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Allow timeout reads and changes" })
    .click();
  await expect(
    page.getByText("Display timeout access is on.", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Remove timeout access" }).click();
  await expect(
    page.getByText("Display timeout access is off.", { exact: true }),
  ).toBeVisible();
  expect(writes).toEqual([
    `${service}/display/enrollment`,
    `${service}/display/enrollment`,
  ]);
});

test("shows no display setting for a radio that BunnyUI has not tested", async ({
  page,
}) => {
  const mock = await fakeDisplay(page, { offered: false });
  await page.goto(home);
  await expect(
    page.getByRole("link", { name: "Radio name", exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: /Display timeout/ })).toHaveCount(
    0,
  );
  await page.goto(`${home}/settings/display`);
  await expect(
    page.getByText(
      "BunnyUI has not tested this setting with this firmware and connection.",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Read timeout from radio" }),
  ).toHaveCount(0);
  expect(mock.submissions).toEqual([]);
});
