import { expect, type Locator, type Page, test } from "@playwright/test";
import type { Snapshot } from "../../contracts/foundation-client/types.gen";
import { renewedSignIn } from "./fixture-auth";
import { withPermissions } from "./page-checks";
import { controlEvents, stopLiveUpdates } from "./workspace-controls";

const signIn = renewedSignIn();

test.use({
  hasTouch: true,
  isMobile: true,
  viewport: { width: 320, height: 600 },
});

test.beforeEach(async ({ context, request, page }) => {
  await signIn(context, request);
  await withPermissions(page, ["rules:manage"]);
});

function centerIsReachable(field: Locator): Promise<boolean> {
  return field.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return element.contains(
      document.elementFromPoint(
        rect.left + rect.width / 2,
        rect.top + rect.height / 2,
      ),
    );
  });
}

test("keeps the focused radio and its suggestions in reach with enlarged phone text", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const snapshot = (await response.json()) as Snapshot;
    const sample = snapshot.nodes[0];
    if (!sample) throw new Error("The fixture needs a radio.");
    const nodes = Array.from({ length: 30 }, (_, index) => ({
      ...sample,
      protocol: "meshtastic",
      id: `fictional-${index}`,
      name: `Fictional relay ${String(index).padStart(2, "0")}`,
    }));
    await route.fulfill({
      response,
      json: { ...snapshot, fixture: false, sources: [], nodes },
    });
  });
  await page.goto("/settings/alerts/new");
  await expect(page.locator(".connection-notice")).toContainText(
    "Live updates stopped",
  );
  await page.getByLabel("Which radio", { exact: true }).selectOption("one");
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await expect(page.locator("html")).toHaveCSS("font-size", "32px");
  const radio = page.getByRole("combobox", { name: "Radio", exact: true });
  await radio.tap();
  const options = page
    .getByRole("listbox", { name: "Suggestions" })
    .getByRole("option");
  await expect(options).toHaveCount(30);
  await expect.poll(() => centerIsReachable(radio)).toBe(true);

  await radio.press("ArrowUp");
  await expect(options.last()).toHaveAttribute("aria-selected", "true");
  // A long choice can have several lines of metadata below its name.
  await expect
    .poll(() => centerIsReachable(options.last().locator("bdi").first()))
    .toBe(true);
  await expect.poll(() => centerIsReachable(radio)).toBe(true);
  await page.keyboard.press("Enter");
  await expect(radio).toHaveValue("Fictional relay 29");
  await expect(radio).toBeFocused();
  await expect(options).toHaveCount(0);
});

// Headless Chromium has no on-screen keyboard. Drive the visual viewport events
// of a browser that leaves the layout viewport at its original height.
async function visualKeyboard(
  page: Page,
  height: number,
  offsetTop = 0,
  scale = 1,
): Promise<void> {
  await page.evaluate(
    ({ height, offsetTop, scale }) => {
      const view = window.visualViewport;
      if (!view) throw new Error("The browser needs a visual viewport.");
      for (const [key, value] of Object.entries({ height, offsetTop, scale }))
        Object.defineProperty(view, key, { configurable: true, value });
      view.dispatchEvent(new Event("resize"));
    },
    { height, offsetTop, scale },
  );
}

test("keeps the password form above a visual-only keyboard and restores space after dismissal", async ({
  page,
}) => {
  await controlEvents(page);
  await page.goto("/settings/account/password");
  const field = page.getByLabel("New password", { exact: true });
  await field.tap();
  const shell = page.getByTestId("foundation-workspace");
  await visualKeyboard(page, 300, 12);
  await expect.poll(async () => (await shell.boundingBox())?.height).toBe(300);
  await expect.poll(async () => (await shell.boundingBox())?.y).toBe(12);
  await expect.poll(() => centerIsReachable(field)).toBe(true);
  await field.fill("Fictional new password");
  await page.keyboard.press("Tab");
  const submit = page.getByRole("button", {
    name: "Change password",
    exact: true,
  });
  await expect(submit).toBeFocused();
  const box = await submit.boundingBox();
  expect(box && box.y + box.height).toBeLessThanOrEqual(312);
  await expect.poll(() => centerIsReachable(submit)).toBe(true);
  await visualKeyboard(page, 600);
  await expect.poll(async () => (await shell.boundingBox())?.height).toBe(600);
  await expect(field).toHaveValue("Fictional new password");
  await field.focus();
  await visualKeyboard(page, 300, 0, 2);
  await expect(shell).toHaveCSS("height", "600px");
  await expect(page.locator("html")).not.toHaveAttribute(
    "data-keyboard-viewport",
  );
});

test("opens a long confirmation at the question on a short landscape screen", async ({
  page,
}) => {
  await controlEvents(page);
  await withPermissions(page, ["admin"]);
  const name = "Fictional".repeat(7);
  await page.route("**/api/v1/auth/credentials**", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            id: "synthetic-key",
            name,
            scopes: ["observe:read"],
            created_at: "2026-12-12T10:00:00Z",
            expires_at: null,
            last_used_at: null,
            revoked_at: null,
          },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.setViewportSize({ width: 640, height: 320 });
  await page.goto("/settings/access");
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await expect(page.locator("html")).toHaveCSS("font-size", "32px");
  const opener = page.getByRole("button", { name: `Remove key ${name}` });
  await opener.tap();
  const dialog = page.getByRole("dialog", {
    name: `Remove the API key ${name}?`,
  });
  await expect(dialog.getByRole("heading")).toBeFocused();
  await expect
    .poll(() => dialog.evaluate((element) => element.scrollTop))
    .toBe(0);
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("gives a connection checkbox a full touch target on its label", async ({
  page,
}) => {
  await controlEvents(page);
  await withPermissions(page, ["admin"]);
  await page.goto("/sources/settings/new-server");
  await page
    .getByText("Advanced: sign-in, encryption, mesh group, and limit", {
      exact: true,
    })
    .tap();
  const checkbox = page.getByRole("checkbox", {
    name: "Encrypt the connection",
  });
  const height = await checkbox.evaluate(
    (input) => input.closest("label")?.getBoundingClientRect().height,
  );
  expect(height).toBeGreaterThanOrEqual(44);
  const before = await checkbox.isChecked();
  await page.getByText("Encrypt the connection", { exact: true }).tap();
  await expect(checkbox).toBeChecked({ checked: !before });
});
