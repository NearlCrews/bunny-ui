import AxeBuilder from "@axe-core/playwright";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Identity,
  IdentityLinkCandidate,
  IdentityLinkView,
} from "../../contracts/foundation-client/types.gen";
import {
  allowReauthentication,
  compactInspector,
  fixtureMetadata,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import { expectReflow } from "./page-checks";
import {
  backLink,
  moveTo,
  openInspector,
  openRadioPage,
  radioRow,
  selectionPanel,
} from "./workspace-controls";

let authenticated: Awaited<ReturnType<APIRequestContext["storageState"]>>;
const candidate: IdentityLinkCandidate = {
  node_id: "fixture-successor",
  name: "Fixture Ridge successor",
  native_id: "!12345678",
  watched: false,
};

function group(active = true): IdentityLinkView {
  return {
    id: "019b55b4-0000-7000-8000-000000000001",
    revision: active ? 1 : 2,
    network_id: "fixture-meshtastic",
    protocol: "meshtastic",
    members: ["fixture-ridge", candidate.node_id],
    active,
    created_at: "2026-12-24T12:00:00Z",
    updated_at: "2026-12-24T12:00:00Z",
  };
}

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

async function mockReads(
  page: Page,
  current: () => IdentityLinkView | null = () => null,
): Promise<void> {
  await page.route("**/api/v1/nodes/*/identity/links?*", async (route) => {
    const active = new URL(route.request().url()).searchParams.get("active");
    const row = current();
    await route.fulfill({
      json: {
        groups: row && String(row.active) === active ? [row] : [],
        next_after: null,
      },
    });
  });
  await page.route(
    "**/api/v1/nodes/*/identity/link-candidates?*",
    async (route) => {
      await route.fulfill({
        json: { candidates: [candidate], next_after: null },
      });
    },
  );
}

async function openLinks(page: Page): Promise<void> {
  await page.goto("/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  await openRadioPage(page, "Previous IDs");
  await expect(selectionPanel(page)).toContainText(
    /This radio has no linked IDs.|Linked IDs/,
  );
}

async function selectCandidate(page: Page): Promise<void> {
  await page.getByLabel("Find the other ID", { exact: true }).fill("!12345678");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const choice = page.getByRole("checkbox", {
    name: /Fixture Ridge successor/,
  });
  await expect(choice).toBeVisible();
  await choice.focus();
  await page.keyboard.press("Space");
  await expect(choice).toBeChecked();
  await page.getByRole("button", { name: "Link them", exact: true }).click();
}

test("reviews linking by native ID, explains preserved identity, and restores keyboard focus", async ({
  page,
}, testInfo) => {
  let current: IdentityLinkView | null = null;
  const writes: unknown[] = [];
  await mockReads(page, () => current);
  await page.route("**/api/v1/identity-links", async (route) => {
    writes.push(route.request().postDataJSON());
    current = group();
    await route.fulfill({ json: current });
  });
  await openLinks(page);
  await selectCandidate(page);
  const dialog = page.getByRole("dialog", {
    name: "Link these IDs?",
  });
  await expect(dialog).toContainText("Fixture Ridge successor (!12345678)");
  await expect(dialog).toContainText(
    "Each ID keeps its own watch, rules, and messages.",
  );
  await page.screenshot({
    path: testInfo.outputPath("link-review-1440.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", {
      name: "Link them",
      exact: true,
    }),
  ).toBeFocused();
  expect(writes).toEqual([]);
  await page.getByRole("button", { name: "Link them", exact: true }).click();
  await page.getByRole("button", { name: "Link the IDs", exact: true }).click();
  await expect(selectionPanel(page)).toContainText("Linked IDs");
  expect(writes).toEqual([{ members: ["fixture-ridge", candidate.node_id] }]);
});

/** Hold every later links read until the test releases it. */
async function holdLinkReads(
  page: Page,
): Promise<{ count: () => number; release: () => void }> {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolveGate) => {
    release = resolveGate;
  });
  let reads = 0;
  await page.route("**/api/v1/nodes/*/identity/links?*", async (route) => {
    reads += 1;
    await gate;
    await route.fallback();
  });
  return { count: () => reads, release };
}

/** The open dialog makes this button inert, so a pointer cannot reach it. */
async function refreshBehindDialog(page: Page): Promise<void> {
  await page
    .locator(".mesh-page-list button")
    .filter({ hasText: "Refresh now" })
    .evaluate((button: HTMLButtonElement) => {
      button.click();
    });
}

test("returns focus to the review control after a refresh overlaps the review, and retries the same request", async ({
  page,
}) => {
  const writes: { body: unknown; key: string | undefined }[] = [];
  await mockReads(page);
  await page.route("**/api/v1/identity-links", async (route) => {
    writes.push({
      body: route.request().postDataJSON(),
      key: route.request().headers()["idempotency-key"],
    });
    if (writes.length === 1) await route.abort("failed");
    else await route.fulfill({ json: group() });
  });
  await openLinks(page);
  await selectCandidate(page);
  const section = selectionPanel(page);
  const dialog = page.getByRole("dialog", {
    name: "Link these IDs?",
  });
  const review = page.getByRole("button", {
    name: "Link them",
    exact: true,
  });
  const confirm = page.getByRole("button", {
    name: "Link the IDs",
    exact: true,
  });
  await expect(dialog).toBeVisible();

  // A read in the background does not hold up the person.
  const canceled = await holdLinkReads(page);
  try {
    await refreshBehindDialog(page);
    await expect.poll(canceled.count).toBe(2);
    await expect(confirm).toBeEnabled();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(review).toBeFocused();
    const answered = page.waitForResponse(/\/identity\/links\?/);
    canceled.release();
    await answered;
    await expect(review).toBeEnabled();
    await expect(review).toBeFocused();
  } finally {
    canceled.release();
  }
  expect(writes).toEqual([]);

  await page.keyboard.press("Enter");
  await confirm.click();
  await expect(confirm).toBeEnabled();
  expect(writes).toHaveLength(1);
  const resume = page.getByRole("button", {
    name: "Finish the last change",
    exact: true,
  });
  const retained = await holdLinkReads(page);
  try {
    await refreshBehindDialog(page);
    await expect.poll(retained.count).toBe(2);
    await page.keyboard.press("Escape");
    await expect(resume).toBeFocused();
    const answered = page.waitForResponse(/\/identity\/links\?/);
    retained.release();
    await answered;
    await expect(resume).toBeFocused();
  } finally {
    retained.release();
  }
  await page.keyboard.press("Enter");
  await confirm.click();
  await expect(section).toContainText("BunnyUI shows these IDs together now.");
  expect(writes).toHaveLength(2);
  expect(writes[0]?.body).toEqual({
    members: ["fixture-ridge", candidate.node_id],
  });
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

test("returns to an open review after Back, and gives the focus back when the page is read", async ({
  page,
}) => {
  await mockReads(page);
  await openLinks(page);
  await selectCandidate(page);
  const address = page.url();
  const dialog = page.getByRole("dialog", { name: "Link these IDs?" });
  await expect(dialog).toBeVisible();
  // The browser's own Back also works while a dialog is open.
  await page.goBack();
  await expect(dialog).not.toBeVisible();
  const held = await holdLinkReads(page);
  try {
    await moveTo(page, address);
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Link the IDs", exact: true }),
    ).toBeDisabled();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    const heading = page.locator("#mesh-inspector-heading");
    await expect(heading).toBeFocused();
    held.release();
    await expect(
      page.getByRole("button", { name: "Link them", exact: true }),
    ).toBeFocused();

    // A person who went elsewhere in the meantime stays there.
    await page.keyboard.press("Enter");
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await backLink(page).focus();
    await refreshBehindDialog(page);
    await expect.poll(held.count).toBeGreaterThanOrEqual(4);
    await expect(backLink(page)).toBeFocused();
  } finally {
    held.release();
  }
});

test("keeps a lost-response decision through cancel, a narrow window, and a newer membership read", async ({
  page,
}) => {
  let current: IdentityLinkView | null = null;
  const writes: { body: unknown; key: string | undefined }[] = [];
  await mockReads(page, () => current);
  await page.route("**/api/v1/identity-links", async (route) => {
    writes.push({
      body: route.request().postDataJSON(),
      key: route.request().headers()["idempotency-key"],
    });
    current = group();
    if (writes.length === 1) await route.abort("failed");
    else await route.fulfill({ json: current });
  });
  await openLinks(page);
  await selectCandidate(page);
  const confirm = page.getByRole("button", {
    name: "Link the IDs",
    exact: true,
  });
  await confirm.click();
  await expect(confirm).toBeEnabled();
  await page.keyboard.press("Escape");
  await compactInspector(page);
  await refreshBehindDialog(page);
  await expect(selectionPanel(page)).toContainText("Linked IDs");
  await page
    .getByRole("button", { name: "Finish the last change", exact: true })
    .click();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI shows these IDs together now.",
  );
  expect(writes).toHaveLength(2);
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

test("keeps a lost link decision when a later retry is denied permission", async ({
  page,
}) => {
  const writes: { body: unknown; key: string | undefined }[] = [];
  await mockReads(page);
  await page.route("**/api/v1/identity-links", async (route) => {
    writes.push({
      body: route.request().postDataJSON(),
      key: route.request().headers()["idempotency-key"],
    });
    if (writes.length === 1) await route.abort("failed");
    else if (writes.length === 2)
      await route.fulfill({
        status: 403,
        contentType: "application/problem+json",
        json: {
          status: 403,
          code: "permission_denied",
          detail: "Fictional link denial.",
        },
      });
    else await route.fulfill({ json: group() });
  });
  await openLinks(page);
  await selectCandidate(page);
  const dialog = page.getByRole("dialog", {
    name: "Link these IDs?",
  });
  const confirm = page.getByRole("button", {
    name: "Link the IDs",
    exact: true,
  });
  await confirm.click();
  await expect(dialog).toContainText("The service could not be reached");
  await confirm.click();
  await expect(dialog).toContainText("Fictional link denial.");
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", {
      name: "Link them",
      exact: true,
    }),
  ).toBeDisabled();
  await page
    .getByRole("button", { name: "Finish the last change", exact: true })
    .click();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "BunnyUI shows these IDs together now.",
  );
  expect(writes).toHaveLength(3);
  expect(writes[0]?.key).toBeTruthy();
  for (const write of writes) expect(write).toEqual(writes[0]);
});

/** Let the page replace an expired session with a synthetic one. */

for (const kind of ["link", "unlink"] as const) {
  const linking = kind === "link";
  const body = linking
    ? { members: ["fixture-ridge", candidate.node_id] }
    : { revision: 1 };

  /** Open the review, and answer each change with the next reply. */
  async function startChange(
    page: Page,
    replies: Array<"lost" | "saved" | 401>,
  ) {
    let current = linking ? null : group();
    const writes: { body: unknown; key: string | undefined }[] = [];
    await allowReauthentication(page);
    await mockReads(page, () => current);
    await page.route(
      linking
        ? "**/api/v1/identity-links"
        : "**/api/v1/identity-links/*/unlink",
      async (route) => {
        writes.push({
          body: route.request().postDataJSON() as unknown,
          key: route.request().headers()["idempotency-key"],
        });
        const reply = replies[writes.length - 1];
        if (reply === "lost") await route.abort("failed");
        else if (reply === 401)
          await route.fulfill({
            status: 401,
            contentType: "application/problem+json",
            json: {
              status: 401,
              code: "auth_required",
              detail: "Sign in again.",
            },
          });
        else {
          current = group(linking);
          await route.fulfill({ json: current });
        }
      },
    );
    await openLinks(page);
    const section = selectionPanel(page);
    const review = section.getByRole("button", {
      name: linking ? "Link them" : "Unlink these IDs",
      exact: true,
    });
    if (linking) await selectCandidate(page);
    else await review.click();
    const dialog = page.getByRole("dialog", {
      name: linking ? "Link these IDs?" : "Unlink these IDs?",
    });
    return {
      writes,
      section,
      review,
      dialog,
      confirm: dialog.getByRole("button", {
        name: linking ? "Link the IDs" : "Unlink the IDs",
        exact: true,
      }),
      resume: section.getByRole("button", {
        name: "Finish the last change",
        exact: true,
      }),
      done: linking
        ? "BunnyUI shows these IDs together now."
        : "These IDs are separate again.",
    };
  }

  test(`clears a rejected ${kind} decision after reauthentication, and starts a new one`, async ({
    page,
  }) => {
    const { writes, section, review, dialog, confirm, resume, done } =
      await startChange(page, [401, "saved"]);
    await confirm.click();
    await reauthenticate(page);

    // The review stays open, so that the operator can still retry it.
    await expect(dialog).toBeVisible();
    await expect(confirm).toBeEnabled();
    expect(writes).toHaveLength(1);
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    await expect(review).toBeFocused();
    await expect(resume).toHaveCount(0);
    await expect(section).not.toContainText("It may already be done");
    if (linking) {
      const choice = section.getByRole("checkbox", {
        name: /Fixture Ridge successor/,
      });
      await choice.uncheck();
      await choice.check();
    }

    await review.click();
    await confirm.click();
    await expect(section).toContainText(done);
    expect(writes.map((write) => write.body)).toEqual([body, body]);
    expect(writes[0]?.key).toBeTruthy();
    expect(writes[1]?.key).toBeTruthy();
    expect(writes[1]?.key).not.toBe(writes[0]?.key);
  });

  test(`keeps a lost ${kind} decision through reauthentication and dismissal`, async ({
    page,
  }) => {
    const { writes, section, review, dialog, confirm, resume, done } =
      await startChange(page, ["lost", 401, "saved"]);
    await confirm.click();
    await expect(dialog).toContainText("The service could not be reached");
    await confirm.click();
    await reauthenticate(page);

    await expect(confirm).toBeEnabled();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(resume).toBeFocused();
    await expect(section).toContainText("It may already be done");
    await expect(review).toBeDisabled();
    await resume.click();
    await confirm.click();
    await expect(section).toContainText(done);
    expect(writes).toHaveLength(3);
    expect(writes[0]?.body).toEqual(body);
    expect(writes[0]?.key).toBeTruthy();
    for (const write of writes) expect(write).toEqual(writes[0]);
  });
}

test("keeps expanded text clear of the focused disclosure outline at 320 pixels", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 900 });
  await page.goto("/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  const summary = (await openInspector(page)).locator("> summary");
  // Return by keyboard, so that the browser draws the focus outline.
  await page.keyboard.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await expect(summary).toBeFocused();
  const layout = await summary.evaluate((element) => {
    const style = getComputedStyle(element);
    const next = element.nextElementSibling?.firstElementChild;
    if (!next) throw new Error("The disclosure needs expanded content");
    return {
      gap:
        next.getBoundingClientRect().top -
        element.getBoundingClientRect().bottom,
      outline:
        Number.parseFloat(style.outlineWidth) +
        Number.parseFloat(style.outlineOffset),
    };
  });
  expect(layout.outline).toBeGreaterThan(0);
  expect(layout.gap).toBeGreaterThanOrEqual(layout.outline);
});

test("lists earlier links after the IDs are unlinked", async ({ page }) => {
  await mockReads(page, () => group(false));
  await openLinks(page);
  await expect(selectionPanel(page)).toContainText(
    "This radio has no linked IDs.",
  );
  const earlier = await openInspector(page);
  await expect(earlier.locator("> summary")).toHaveText(
    "Links that were undone",
  );
  await expect(earlier).toContainText("Unlinked");
  await expect(earlier).toContainText("Fixture Ridge");
  await expect(earlier).toContainText(candidate.node_id);
});

test("unlinks with the reviewed revision and retries the original request after a lost response", async ({
  page,
}) => {
  let current = group();
  const writes: { body: unknown; key: string | undefined }[] = [];
  await mockReads(page, () => current);
  await page.route("**/api/v1/identity-links/*/unlink", async (route) => {
    writes.push({
      body: route.request().postDataJSON(),
      key: route.request().headers()["idempotency-key"],
    });
    current = group(false);
    if (writes.length === 1) await route.abort("failed");
    else await route.fulfill({ json: current });
  });
  await openLinks(page);
  await page
    .getByRole("button", { name: "Unlink these IDs", exact: true })
    .click();
  const confirm = page.getByRole("button", {
    name: "Unlink the IDs",
    exact: true,
  });
  await confirm.click();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText(
    "These IDs are separate again.",
  );
  expect(writes).toHaveLength(2);
  expect(writes[0]?.body).toEqual({ revision: 1 });
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

test("shows observer membership and reversible history at 320 pixels with enlarged text", async ({
  page,
}, testInfo) => {
  await mockReads(page, () => group());
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const owner = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...owner, permissions: ["observe:read"] },
    });
  });
  await page.setViewportSize({ width: 320, height: 900 });
  await openLinks(page);
  await expect(selectionPanel(page)).toContainText("Linked IDs");
  await expect(
    page.getByRole("button", { name: "Unlink these IDs", exact: true }),
  ).toHaveCount(0);
  await expect(selectionPanel(page)).toContainText(
    "Only an administrator can link IDs.",
  );
  await page.screenshot({
    path: testInfo.outputPath("linked-observer-320.png"),
  });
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
