import { expect, type Page, test } from "@playwright/test";
import type {
  Release,
  UpdateSettingsInput,
  UpdateState,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectLargeText,
} from "./page-checks";

const signIn = renewedSignIn();
const COMMAND = "cd /home/fictional/bunny-ui && ./deploy/compose.sh update";
const RELEASES = "https://github.com/NearlCrews/bunny-ui/releases";

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === fixtureMetadata.origin
      ? route.continue()
      : route.abort();
  });
});

const text = (value: string) => ({
  text: value,
  strong: false,
  code: false,
  href: null,
});

const release = (
  version: string,
  published_at: string,
  ...items: string[]
): Release => ({
  version,
  url: `${RELEASES}/tag/v${version}`,
  published_at,
  notes: {
    blocks: [
      { kind: "heading", spans: [text("On the map")] },
      ...items.map((item) => ({ kind: "item" as const, spans: [text(item)] })),
    ],
    cut: false,
  },
});

const NEWEST = release(
  "0.1.8",
  "2027-01-09T12:00:00Z",
  "The fictional map shows the new line between two hills.",
  "A radio keeps its color after a restart.",
);
NEWEST.notes.blocks.push(
  { kind: "heading", spans: [text("Installing")] },
  {
    kind: "paragraph",
    spans: [
      text("Open "),
      { ...text("Settings"), strong: true },
      text(", or read "),
      { ...text("the guide"), href: "https://example.org/guide?a=1&b=2" },
      text(". The option is "),
      { ...text("--usb"), code: true },
      text("."),
    ],
  },
  {
    kind: "code",
    spans: [{ ...text("./deploy/compose.sh up\n  --usb"), code: true }],
  },
);

const available: UpdateState = {
  installed: "0.1.7",
  local_build: false,
  revision: 3,
  check_enabled: true,
  skipped_version: null,
  checked_at: "2027-01-10T14:05:00Z",
  problem: null,
  releases: [NEWEST],
  notice: true,
  command: COMMAND,
};
const current: UpdateState = { ...available, releases: [], notice: false };

/** Answer as the service does, and remember each change. */
async function open(page: Page, initial: UpdateState, path = "/settings") {
  const server = { state: initial, reads: 0, conflict: false };
  const writes: UpdateSettingsInput[] = [];
  await page.route("**/api/v1/updates", (route) => {
    server.reads += 1;
    return route.fulfill({ json: server.state });
  });
  await page.route("**/api/v1/updates/settings", (route) => {
    const request = route.request();
    expect(request.method()).toBe("PUT");
    expect(request.headers()["idempotency-key"]).toMatch(/^[\da-f-]{36}$/);
    const body = request.postDataJSON() as UpdateSettingsInput;
    writes.push(body);
    if (server.conflict) {
      server.conflict = false;
      return route.fulfill({
        status: 409,
        json: {
          code: "revision_conflict",
          detail: "Someone else changed this in the meantime.",
        },
      });
    }
    expect(body.revision).toBe(server.state.revision);
    const releases = body.check_enabled ? initial.releases : [];
    server.state = {
      ...server.state,
      ...body,
      revision: body.revision + 1,
      releases,
      notice:
        releases.length > 0 && body.skipped_version !== releases[0]?.version,
    };
    return route.fulfill({ json: server.state });
  });
  await page.goto(path);
  return { server, writes, panel: page.locator(".app-panel-content") };
}

test("a badge leads to the changes, and a skip takes it away", async ({
  page,
}) => {
  const { panel, writes } = await open(page, available, "/map");
  const settings = page.getByRole("link", { name: "Settings, 1 update" });
  await settings.click();
  const rows = panel.getByRole("list", { name: "Settings" }).locator("a");
  await expect(rows.first()).toContainText("BunnyUI 0.1.8 is available");
  await rows.first().click();
  await expect(page).toHaveURL(/\/settings\/updates$/);
  await expect(
    panel.getByRole("heading", { level: 1, name: "Updates" }),
  ).toBeFocused();
  await expect(panel.getByText("BunnyUI 0.1.8 is available.")).toBeVisible();
  await expect(panel.getByText("Installed: 0.1.7")).toBeVisible();
  await expect(panel.locator("pre").first()).toHaveText(COMMAND);

  const skip = panel.getByRole("button", { name: "Skip this version" });
  await skip.focus();
  await skip.press("Enter");
  const undo = panel.getByRole("button", { name: "Show it again" });
  await expect(undo).toBeFocused();
  await expect(panel.getByText("You skipped BunnyUI 0.1.8.")).toBeVisible();
  // The changes stay readable.
  await expect(panel.getByRole("heading", { name: /^0\.1\.8/ })).toBeVisible();
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(rows.last()).toContainText("BunnyUI 0.1.7");
  await rows.last().click();
  await undo.click();
  await expect(skip).toBeVisible();
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(settings).toBeVisible();
  expect(writes).toEqual([
    { revision: 3, check_enabled: true, skipped_version: "0.1.8" },
    { revision: 4, check_enabled: true, skipped_version: null },
  ]);
});

test("the closed menu says that an update waits", async ({ page }) => {
  await open(page, available, "/map");
  await page.getByRole("button", { name: "Hide menu" }).click();
  const reopen = page.getByRole("button", { name: "Show menu, 1 update" });
  await expect(reopen).toBeVisible();
  await captureReference(page, "updates", "closed-menu", false);
  await reopen.click();
  await expect(page.getByRole("button", { name: "Hide menu" })).toBeVisible();
});

test("notes are text, and only links lead away", async ({ page }) => {
  const hostile = release("0.1.8", "2027-01-09T12:00:00Z");
  hostile.notes.blocks = [
    {
      kind: "paragraph",
      spans: [
        text('<img src=x onerror="document.title = 1"><b>bold</b> &amp; '),
        text("[x](javascript:alert)"),
      ],
    },
  ];
  hostile.notes.cut = true;
  const { panel, server } = await open(
    page,
    { ...available, releases: [hostile, { ...NEWEST, version: "0.1.7" }] },
    "/settings/updates",
  );
  const [first, second] = [0, 1].map((place) =>
    panel.locator(".release-notes").nth(place),
  );
  await expect(first as NonNullable<typeof first>).toHaveText(
    '<img src=x onerror="document.title = 1"><b>bold</b> &amp; [x](javascript:alert)',
  );
  await expect(
    (first as NonNullable<typeof first>).locator("img, b, a"),
  ).toHaveCount(0);
  await expect(
    panel.getByText("The rest of these notes is on GitHub."),
  ).toBeVisible();
  const notes = second as NonNullable<typeof second>;
  await expect(notes.getByRole("listitem")).toHaveCount(2);
  await expect(notes.getByRole("heading", { level: 4 })).toHaveText([
    "On the map",
    "Installing",
  ]);
  await expect(notes.locator("strong")).toHaveText("Settings");
  await expect(notes.locator("pre")).toHaveText(
    "./deploy/compose.sh up\n  --usb",
  );
  const guide = notes.getByRole("link", { name: "the guide" });
  await expect(guide).toHaveAttribute(
    "href",
    "https://example.org/guide?a=1&b=2",
  );
  for (const link of await panel.locator("a").all()) {
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("rel", "noreferrer");
  }
  // A change shows the same notes once more, and not twice.
  await panel.getByRole("button", { name: "Skip this version" }).click();
  await expect(panel.getByText("You skipped")).toBeVisible();
  await expect(notes.getByRole("listitem")).toHaveCount(2);
  expect(server.state.revision).toBe(4);
});

test("the command can be copied", async ({ context, page }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const { panel } = await open(page, available, "/settings/updates");
  await panel.getByRole("button", { name: "Copy", exact: true }).click();
  await expect(panel.getByText("Command copied.")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    COMMAND,
  );
});

test("the check can be turned off and on", async ({ page }) => {
  const { panel, writes } = await open(page, available, "/settings/updates");
  const check = panel.getByRole("switch", { name: "Look for new versions" });
  await expect(check).toBeChecked();
  await check.press("Space");
  await expect(check).not.toBeChecked();
  await expect(panel.getByText("is available")).toHaveCount(0);
  await expect(panel.getByText("newest version")).toHaveCount(0);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(
    page.getByRole("link", { name: "Settings", exact: true }),
  ).toBeVisible();
  await panel.getByRole("link", { name: /^Updates/ }).click();
  await check.click();
  await expect(panel.getByText("BunnyUI 0.1.8 is available.")).toBeVisible();
  expect(writes.map((body) => body.check_enabled)).toEqual([false, true]);
});

test("a change that someone else made shows what is stored now", async ({
  page,
}) => {
  const { panel, server, writes } = await open(
    page,
    available,
    "/settings/updates",
  );
  const skip = panel.getByRole("button", { name: "Skip this version" });
  await expect(skip).toBeVisible();
  server.state = { ...available, revision: 9 };
  server.conflict = true;
  await skip.click();
  await expect(panel.getByRole("alert")).toHaveText(
    "Someone else changed this in the meantime.",
  );
  await skip.click();
  await expect(panel.getByText("You skipped")).toBeVisible();
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(writes.map((body) => body.revision)).toEqual([3, 9]);
});

test("a read that fails can be repeated", async ({ page }) => {
  await page.route("**/api/v1/updates", (route) => route.abort());
  await page.goto("/settings/updates");
  const panel = page.locator(".app-panel-content");
  const again = panel.getByRole("button", { name: "Try again" });
  await expect(again).toBeVisible();
  await expect(panel.getByRole("alert")).toContainText("could not be reached");
  await page.unroute("**/api/v1/updates");
  await page.route("**/api/v1/updates", (route) =>
    route.fulfill({ json: current }),
  );
  await again.click();
  await expect(panel.getByText("You have the newest version.")).toBeVisible();
});

test("the replay has no updates", async ({ page }) => {
  const answer = page.waitForResponse("**/api/v1/updates");
  await page.goto("/settings");
  expect(await (await answer).json()).toBeNull();
  const panel = page.locator(".app-panel-content");
  await expect(panel.getByRole("link", { name: /^Account/ })).toBeVisible();
  await expect(panel.getByRole("link", { name: /^Updates/ })).toHaveCount(0);
  await page.goto("/settings/updates");
  await expect(panel.getByText("has no updates")).toBeVisible();
});

test("only an administrator sees updates", async ({ page }) => {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      json: { ...(await response.json()), permissions: ["observe:read"] },
    });
  });
  const { server } = await open(page, available, "/settings/updates");
  await expect(
    page.getByText("Only an administrator can see this page."),
  ).toBeVisible();
  await page.goto("/settings");
  await expect(
    page.getByRole("link", { name: "Settings", exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: /^Updates/ })).toHaveCount(0);
  expect(server.reads).toBe(0);
});

const STATES: Record<string, UpdateState> = {
  available,
  several: {
    ...available,
    installed: "0.1.5",
    local_build: true,
    releases: [
      NEWEST,
      release("0.1.7", "2027-01-02T12:00:00Z", "Install with one command."),
      release("0.1.6", "2026-12-31T12:00:00Z", "A name can be changed."),
    ],
  },
  skipped: { ...available, skipped_version: "0.1.8", notice: false },
  "up-to-date": current,
  unreachable: { ...current, checked_at: null, problem: "unreachable" },
  "check-off": { ...current, check_enabled: false },
  "no-installer": { ...available, command: null },
};

for (const [name, state] of Object.entries(STATES)) {
  test(`updates fit each window: ${name}`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const { panel } = await open(page, state, "/settings/updates");
    await expect(panel.getByRole("switch")).toBeVisible();
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      for (const theme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme: theme });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        await expectAccessible(page, ".app-panel-content");
        if (width > 320)
          await captureReference(
            page,
            "updates",
            `${name}-${width === 390 ? "narrow" : "wide"}-${theme}`,
            false,
          );
      }
    }
    if (name === "several") await expectLargeText(page);
  });
}
