import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Identity,
  IdentityKeyInput,
  IdentityKeyView,
} from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  compactInspector,
  fixtureMetadata,
  fixtureState,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import { expectReflow } from "./page-checks";
import { leaving } from "./radio-mesh";
import {
  backLink,
  openInspector,
  openRadioPage,
  radioRow,
  refreshObservations,
  selectionPanel,
  stopLiveUpdates,
} from "./workspace-controls";

const KEY_A = Buffer.alloc(32, 1).toString("base64");
const KEY_B = Buffer.alloc(32, 2).toString("base64");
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

function initialKey(): IdentityKeyView {
  return {
    node_id: "fixture-ridge",
    revision: 4,
    public_key: KEY_A,
    trust: "operator_pinned",
    conflict: true,
    conflicting_key: KEY_B,
    unverified_claim: false,
    updated_at: "2026-12-24T12:00:00Z",
  };
}

async function openReview(page: Page): Promise<void> {
  await page.goto("/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  await openRadioPage(page, "Public key");
  await expect(selectionPanel(page)).toContainText("two different keys");
}

async function capture(page: Page, name: string): Promise<void> {
  const directory = resolve(fixtureState as string, "identity-reference");
  mkdirSync(directory, { recursive: true });
  await page.screenshot({
    path: resolve(directory, name),
    fullPage: !name.includes("320"),
  });
}

test("reviews an explicit key decision and restores keyboard focus on cancel", async ({
  page,
}) => {
  let key = initialKey();
  const writes: IdentityKeyInput[] = [];
  await page.route("**/api/v1/nodes/*/identity", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as IdentityKeyInput;
      writes.push(body);
      key = {
        ...key,
        revision: 5,
        public_key: body.public_key,
        conflict: false,
        conflicting_key: null,
      };
    }
    await route.fulfill({ json: key });
  });
  await openReview(page);
  const panel = selectionPanel(page);
  await expect(panel).toContainText(KEY_A);
  await expect(panel).toContainText(KEY_B);
  await expect(
    page.getByRole("button", { name: "Keep this key", exact: true }),
  ).toBeVisible();
  await capture(page, "identity-conflict-1440.png");
  const review = page.getByRole("button", {
    name: "Trust the other key",
    exact: true,
  });
  await review.click();
  await expect(
    page.getByRole("dialog", { name: "Trust this key?" }),
  ).toContainText(KEY_B);
  await page.keyboard.press("Escape");
  await expect(review).toBeFocused();
  expect(writes).toEqual([]);
  await review.click();
  await page
    .getByRole("button", { name: "Trust this key", exact: true })
    .click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI trusts this key now",
  );
  expect(writes).toEqual([{ revision: 4, public_key: KEY_B }]);
});

test("retries a lost response with the original reviewed revision and request key", async ({
  page,
}) => {
  let key = initialKey();
  const writes: { body: IdentityKeyInput; key: string | undefined }[] = [];
  await page.route("**/api/v1/nodes/*/identity", async (route) => {
    if (route.request().method() === "PUT") {
      writes.push({
        body: route.request().postDataJSON() as IdentityKeyInput,
        key: route.request().headers()["idempotency-key"],
      });
      if (writes.length === 1) {
        key = {
          ...key,
          revision: 5,
          public_key: KEY_B,
          conflict: false,
          conflicting_key: null,
        };
        await route.abort("failed");
        return;
      }
      await route.fulfill({
        json: {
          ...key,
          revision: 5,
          public_key: KEY_B,
          conflict: false,
          conflicting_key: null,
        },
      });
    } else await route.fulfill({ json: key });
  });
  await openReview(page);
  await openInspector(page);
  await page
    .getByLabel("Enter a public key by hand", { exact: true })
    .fill(KEY_B);
  await page
    .getByRole("button", { name: "Trust the key that I entered", exact: true })
    .click();
  const confirm = page.getByRole("button", {
    name: "Trust this key",
    exact: true,
  });
  await confirm.click();
  await expect(confirm).toBeEnabled();
  await compactInspector(page);
  await expect(
    page.getByRole("dialog", { name: "Trust this key?" }),
  ).toBeVisible();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI trusts this key now",
  );
  expect(writes).toHaveLength(2);
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

interface KeyWrite {
  body: IdentityKeyInput;
  key: string | undefined;
}

/** Serve the key view, and answer each key change with the next reply. */
async function mockKeyWrites(
  page: Page,
  replies: Array<"lost" | "saved" | 401 | 403 | 404>,
): Promise<KeyWrite[]> {
  let view = initialKey();
  const writes: KeyWrite[] = [];
  await page.route("**/api/v1/nodes/*/identity", async (route) => {
    if (route.request().method() !== "PUT") {
      await route.fulfill({ json: view });
      return;
    }
    const body = route.request().postDataJSON() as IdentityKeyInput;
    writes.push({ body, key: route.request().headers()["idempotency-key"] });
    const reply = replies[writes.length - 1];
    if (reply === "lost" || reply === "saved") {
      view = {
        ...view,
        revision: 5,
        public_key: body.public_key,
        conflict: false,
        conflicting_key: null,
      };
      if (reply === "lost") await route.abort("failed");
      else await route.fulfill({ json: view });
      return;
    }
    await route.fulfill({
      status: reply ?? 500,
      contentType: "application/problem+json",
      json: {
        status: reply ?? 500,
        code: reply === 403 ? "permission_denied" : "fictional_rejection",
        detail: `Fictional key response ${reply}.`,
      },
    });
  });
  return writes;
}

async function startKeyChange(page: Page): Promise<void> {
  await openInspector(page);
  await page
    .getByLabel("Enter a public key by hand", { exact: true })
    .fill(KEY_B);
  await page
    .getByRole("button", { name: "Trust the key that I entered", exact: true })
    .click();
}

test("keeps a lost key decision through dismissal, a narrow window, and a newer revision", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const writes = await mockKeyWrites(page, ["lost", "saved"]);
  await openReview(page);
  await startKeyChange(page);
  const dialog = page.getByRole("dialog", { name: "Trust this key?" });
  const confirm = page.getByRole("button", {
    name: "Trust this key",
    exact: true,
  });
  const resume = page.getByRole("button", {
    name: "Finish the last change",
    exact: true,
  });
  const review = page.getByRole("button", {
    name: "Trust the key that I entered",
    exact: true,
  });
  await confirm.click();
  await expect(dialog).toContainText("The service could not be reached");
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect(resume).toBeFocused();
  await expect(review).toBeDisabled();

  await compactInspector(page);
  await expect(resume).toBeVisible();
  const reloaded = page.waitForResponse(
    (response) =>
      response.request().method() === "GET" &&
      new URL(response.url()).pathname.endsWith("/identity"),
  );
  await refreshObservations(page);
  expect(((await (await reloaded).json()) as IdentityKeyView).revision).toBe(5);
  await expect(review).toBeDisabled();
  await resume.click();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI trusts this key now",
  );
  await expect(resume).toHaveCount(0);
  await expect(review).toBeEnabled();
  expect(writes).toHaveLength(2);
  expect(writes[0]?.body).toEqual({ revision: 4, public_key: KEY_B });
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

/** Let the page replace an expired session with a synthetic one. */

test("clears a key decision that was rejected before authentication, and starts a new one", async ({
  page,
}) => {
  await allowReauthentication(page);
  const writes = await mockKeyWrites(page, [401, "saved"]);
  await openReview(page);
  await startKeyChange(page);
  const section = selectionPanel(page);
  const dialog = page.getByRole("dialog", { name: "Trust this key?" });
  const confirm = dialog.getByRole("button", {
    name: "Trust this key",
    exact: true,
  });
  const review = page.getByRole("button", {
    name: "Trust the key that I entered",
    exact: true,
  });
  await confirm.click();
  await reauthenticate(page);

  // The review stays open, so that the operator can still retry it.
  await expect(dialog).toBeVisible();
  await expect(confirm).toBeEnabled();
  expect(writes).toHaveLength(1);
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(review).toBeFocused();
  await expect(
    page.getByRole("button", {
      name: "Finish the last change",
      exact: true,
    }),
  ).toHaveCount(0);
  await expect(section).not.toContainText("It may already be done");

  const field = page.getByLabel("Enter a public key by hand", { exact: true });
  await expect(field).toHaveValue(KEY_B);
  await field.fill(KEY_A);
  await review.click();
  await confirm.click();
  await expect(section).toContainText("BunnyUI trusts this key now");
  expect(writes.map((write) => write.body)).toEqual([
    { revision: 4, public_key: KEY_B },
    { revision: 4, public_key: KEY_A },
  ]);
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]?.key).toBeTruthy();
  expect(writes[1]?.key).not.toBe(writes[0]?.key);
});

test("keeps a lost key decision when it is dismissed after reauthentication", async ({
  page,
}) => {
  await allowReauthentication(page);
  const writes = await mockKeyWrites(page, ["lost", 401, "saved"]);
  await openReview(page);
  await startKeyChange(page);
  const section = selectionPanel(page);
  const dialog = page.getByRole("dialog", { name: "Trust this key?" });
  const confirm = dialog.getByRole("button", {
    name: "Trust this key",
    exact: true,
  });
  const resume = page.getByRole("button", {
    name: "Finish the last change",
    exact: true,
  });
  await confirm.click();
  await expect(dialog).toContainText("The service could not be reached");
  await confirm.click();
  await reauthenticate(page);

  await expect(confirm).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect(resume).toBeFocused();
  await expect(section).toContainText("It may already be done");
  await expect(
    page.getByLabel("Enter a public key by hand", { exact: true }),
  ).toBeDisabled();
  await resume.click();
  await confirm.click();
  await expect(section).toContainText("BunnyUI trusts this key now");
  expect(writes).toHaveLength(3);
  expect(writes[0]?.body).toEqual({ revision: 4, public_key: KEY_B });
  expect(writes[0]?.key).toBeTruthy();
  for (const write of writes) expect(write).toEqual(writes[0]);
});

test("keeps a lost key decision through reauthentication and a later permission denial", async ({
  page,
}) => {
  await allowReauthentication(page);
  const writes = await mockKeyWrites(page, ["lost", 401, 403, "saved"]);
  await openReview(page);
  await startKeyChange(page);
  const dialog = page.getByRole("dialog", { name: "Trust this key?" });
  const confirm = page.getByRole("button", {
    name: "Trust this key",
    exact: true,
  });
  const resume = page.getByRole("button", {
    name: "Finish the last change",
    exact: true,
  });
  await confirm.click();
  await expect(dialog).toContainText("The service could not be reached");
  await confirm.click();
  await reauthenticate(page);

  // The denial cannot show whether the first request was recorded.
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(dialog).toContainText("Fictional key response 403.");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(resume).toBeVisible();
  await expect(
    page.getByRole("button", {
      name: "Trust the key that I entered",
      exact: true,
    }),
  ).toBeDisabled();
  await resume.click();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI trusts this key now",
  );
  expect(writes).toHaveLength(4);
  expect(writes[0]?.key).toBeTruthy();
  for (const write of writes) expect(write).toEqual(writes[0]);
});

for (const status of [403, 404] as const)
  test(`returns to editing after a first key change is rejected with ${status}`, async ({
    page,
  }) => {
    const writes = await mockKeyWrites(page, [status, "saved"]);
    await openReview(page);
    await startKeyChange(page);
    const confirm = page.getByRole("button", {
      name: "Trust this key",
      exact: true,
    });
    await confirm.click();
    await expect(
      page.getByRole("dialog", { name: "Trust this key?" }),
    ).not.toBeVisible();
    await expect(selectionPanel(page)).toContainText(
      `Fictional key response ${status}.`,
    );
    await expect(
      page.getByRole("button", {
        name: "Finish the last change",
        exact: true,
      }),
    ).toHaveCount(0);
    await expect(
      page.getByLabel("Enter a public key by hand", { exact: true }),
    ).toHaveValue(KEY_B);
    await page
      .getByRole("button", {
        name: "Trust the key that I entered",
        exact: true,
      })
      .click();
    await confirm.click();
    await expect(selectionPanel(page)).toContainText(
      "BunnyUI trusts this key now",
    );
    expect(writes).toHaveLength(2);
    expect(writes[1]?.key).not.toBe(writes[0]?.key);
  });

test("clears a retained key decision when another node is selected", async ({
  page,
}) => {
  await mockKeyWrites(page, ["lost"]);
  await openReview(page);
  await startKeyChange(page);
  const resume = page.getByRole("button", {
    name: "Finish the last change",
    exact: true,
  });
  await page
    .getByRole("button", { name: "Trust this key", exact: true })
    .click();
  await expect(page.getByRole("dialog")).toContainText(
    "The service could not be reached",
  );
  await page.keyboard.press("Escape");
  await expect(resume).toBeVisible();
  const nodes = page.locator(".radio-rows");
  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
  await expect(selectionPanel(page)).toContainText("Fixture Ridge");
  await backLink(page).click();
  await nodes.getByRole("button", { name: /Fixture Base/ }).click();
  await expect(selectionPanel(page)).toContainText("Fixture Base");
  await backLink(page).click();
  await nodes.getByRole("button", { name: /Fixture Ridge/ }).click();
  await openRadioPage(page, "Public key");
  await openInspector(page);
  await expect(
    page.getByRole("button", {
      name: "Trust the key that I entered",
      exact: true,
    }),
  ).toBeEnabled();
  await expect(resume).toHaveCount(0);
});

test("shows the complete key and node in the form and the confirmation at every width", async ({
  page,
}) => {
  await mockKeyWrites(page, []);
  await openReview(page);
  await openInspector(page);
  const field = page.getByLabel("Enter a public key by hand", { exact: true });
  await field.fill(KEY_B);
  const clipped = () =>
    field.evaluate((element) => ({
      inline: element.scrollWidth - element.clientWidth,
      block: element.scrollHeight - element.clientHeight,
    }));
  const wide = await clipped();
  expect(wide.inline).toBeLessThanOrEqual(1);
  expect(wide.block).toBeLessThanOrEqual(1);

  await compactInspector(page);
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await expect(field).toHaveValue(KEY_B);
  const compact = await clipped();
  expect(compact.inline).toBeLessThanOrEqual(1);
  expect(compact.block).toBeLessThanOrEqual(1);

  await page
    .getByRole("button", { name: "Trust the key that I entered", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Trust this key?" });
  await expect(dialog).toContainText(KEY_B);
  await expect(dialog).toContainText("fixture-ridge");
  const overflow = await dialog.evaluate(
    (element) => element.scrollWidth - element.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("keeps observer key evidence accessible at 320 pixels and 200 percent text", async ({
  page,
}) => {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const owner = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...owner, permissions: ["observe:read"] },
    });
  });
  await page.route("**/api/v1/nodes/*/identity", (route) =>
    route.fulfill({ json: initialKey() }),
  );
  await openReview(page);
  await openInspector(page);
  await expect(
    page.getByLabel("Enter a public key by hand", { exact: true }),
  ).toHaveCount(0);
  await expect(
    selectionPanel(page).getByRole("button", { name: /key/ }),
  ).toHaveCount(0);
  await expect(selectionPanel(page)).toContainText(
    "Only an administrator can choose the key to trust.",
  );
  await compactInspector(page);
  await expect(selectionPanel(page)).toContainText("two different keys");
  await capture(page, "identity-observer-320.png");
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await expectReflow(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(
    accessibility.violations.map((item) => ({
      id: item.id,
      targets: item.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
});
