import { randomUUID } from "node:crypto";
import { expect, type Page, test } from "@playwright/test";
import type {
  RulePreview,
  Snapshot,
} from "../../contracts/foundation-client/types.gen";
import { mockKey } from "./commands-mock";
import {
  allowReauthentication,
  fixtureMetadata,
  reauthenticate,
  renewedSignIn,
  signInFixture,
} from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectLargeText,
  expectSimple,
  withPermissions,
} from "./page-checks";
import { serveOne } from "./radio-mesh";
import {
  check,
  definition,
  item,
  NETWORK,
  OTHER_NETWORK,
  problem,
  RULE,
  RuleService,
  SCHEDULED,
} from "./rules-mock";
import {
  backLink,
  moveTo,
  openAdvanced,
  openSettings,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
  const headers = { Origin: fixtureMetadata.origin };
  const known = (await (
    await request.get("/api/v1/networks")
  ).json()) as unknown[];
  if (!known.length)
    await request.post("/api/v1/networks", {
      headers: { ...headers, "Idempotency-Key": randomUUID() },
      data: { name: "Fictional network" },
    });
});
const signIn = renewedSignIn();

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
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

const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });
const field = (page: Page, name: string) =>
  page.getByLabel(name, { exact: true });
const state = (page: Page) => page.locator(".rule-toggle .metadata");
const runSwitch = (page: Page) =>
  page.getByRole("switch", { name: "Run this rule", exact: true });
const tool = (page: Page, name: string) =>
  page
    .getByRole("list", { name: "Rule tools" })
    .getByRole("link", { name: new RegExp(`^${name}`) });
const heading = (page: Page) => page.locator("#page-heading");
const startEmpty = (page: Page) =>
  page.getByRole("button", { name: /^Start from scratch/ });
const jsonLink = (page: Page) =>
  page.getByRole("link", { name: "Rule as JSON" });
async function edit(page: Page) {
  await tool(page, "Edit rule").click();
  await expect(heading(page)).toHaveText("Edit rule");
}
async function preview(page: Page) {
  await tool(page, "Preview").click();
  await expect(heading(page)).toBeFocused();
  await button(page, "Run preview").click();
}
async function applyJson(page: Page) {
  await button(page, "Apply JSON to the form").click();
  await expect(page.locator(".rule-definition [role=status]")).toContainText(
    "The form shows",
  );
  await backLink(page).click();
  await expect(jsonLink(page)).toBeFocused();
}
const alertIndicator = (page: Page) =>
  page.getByRole("link", { name: /^Alerts,/ });
const alertsRow = (page: Page) =>
  page.locator('#main .link-row[href="/settings/alerts"]');
const rulesList = (page: Page) =>
  page.getByRole("list", { name: "Your rules", exact: true });
const announced = (page: Page) =>
  page
    .locator(".rules-page .action-status[role='status']")
    .filter({ hasText: /\S/ })
    .first();

const capture = (page: Page, name: string, fullPage = true): Promise<void> =>
  captureReference(page, "rules-reference", name, fullPage);

/** List the selects whose chosen text is wider than the room that they have for it. */
const clippedSelects = (page: Page): Promise<string[]> =>
  page.locator(".rule-editor select:visible").evaluateAll((selects) => {
    const context = document.createElement("canvas").getContext("2d");
    if (!context) throw new Error("A canvas is required to measure text.");
    return (selects as HTMLSelectElement[]).flatMap((select) => {
      const style = getComputedStyle(select);
      const text = select.selectedOptions[0]?.text.trim() ?? "";
      context.font = style.font;
      const room =
        select.clientWidth -
        Number.parseFloat(style.paddingInlineStart) -
        Number.parseFloat(style.paddingInlineEnd);
      return context.measureText(text).width > room ? [text] : [];
    });
  });

/** Start a new rule, from a template or from nothing. */
async function startRule(page: Page, template?: string): Promise<void> {
  if (template)
    await page
      .getByRole("button", { name: new RegExp(`^${template}`) })
      .click();
  else await startEmpty(page).click();
  await expect(page).toHaveURL(/\/rules\/new\/edit$/);
  await expect(field(page, "Rule name")).toBeVisible();
}

/** Other files leave networks behind, and the form asks only when there are several. */
async function chooseNetwork(page: Page): Promise<void> {
  if (await field(page, "Mesh group").count())
    await field(page, "Mesh group").selectOption({ index: 1 });
}

async function openRule(page: Page, service: RuleService): Promise<void> {
  await service.install(page);
  await page.goto(`/rules/${RULE}`);
  await expect(heading(page)).toHaveText(service.summary.name);
}
async function openEditor(page: Page, service: RuleService): Promise<void> {
  await openRule(page, service);
  await edit(page);
  await expect(field(page, "Rule name")).toHaveValue(service.draft.name);
}

test("saves a rule limit, reloads it, and shows why a run skipped", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  const window = page.getByRole("combobox", { name: /^Run at most/ });
  const count = page.getByRole("spinbutton", { name: "Run at most" });
  await expect(window.locator("option:checked")).toHaveText("No limit");
  await expect(count).toHaveCount(0);
  await window.selectOption({ label: "times in an hour" });
  await count.fill("4");
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  expect(service.draft.policy).toMatchObject({
    max_runs: 4,
    max_runs_window_seconds: 3600,
  });

  service.recentRuns = service.recentRuns
    .map((run) => ({
      ...run,
      outcome: "skipped",
      reason: "rule_rate_limit",
      next_at: "2026-12-24T13:30:00Z",
      attempts: [],
    }))
    .slice(0, 1);
  await page.reload();
  await edit(page);
  await expect(count).toHaveValue("4");
  await expect(window.locator("option:checked")).toHaveText("times in an hour");
  await backLink(page).click();
  await tool(page, "Activity").click();
  await page.locator(".rule-activity-item summary").first().click();
  await expect(page.locator(".rule-activity-list")).toContainText(
    "this rule reached its limit",
  );
  await expect(page.locator(".rule-activity-list")).toContainText(
    "Can run again",
  );

  await backLink(page).click();
  await edit(page);
  await window.selectOption({ label: "No limit" });
  await expect(count).toHaveCount(0);
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  await page.reload();
  await edit(page);
  await expect(window.locator("option:checked")).toHaveText("No limit");
  await expect(count).toHaveCount(0);
});

// The service runs this rule while the other files run. timed-rules.spec.ts reads its result.
test("creates, corrects, previews, and enables a scheduled rule", async ({
  page,
}) => {
  await page.goto("/nodes");
  await openSettings(page, "Rules");
  await expect(page.locator("#page-heading")).toBeFocused();
  await page.goto("/rules/new");
  await expect(startEmpty(page)).toBeVisible();
  await capture(page, "templates-1440");
  await startRule(page);
  await field(page, "Rule name").fill(SCHEDULED);
  await chooseNetwork(page);
  await field(page, "Event").selectOption("interval");
  await field(page, "Every").fill("1");
  await field(page, "Every: unit").selectOption({ label: "minute" });
  await field(page, "Rule name").press("Enter");

  // An incomplete rule is saved, and the first field to correct has focus.
  await expect(page).toHaveURL(/\/rules\/[0-9a-f-]{36}\/edit$/);
  await expect(announced(page)).toContainText("Rule saved. Correct");
  await expect(field(page, "Text of the notice")).toBeFocused();
  await expect(field(page, "Text of the notice")).toHaveAccessibleDescription(
    /Enter the text of the notice\.$/,
  );
  await field(page, "Text of the notice").fill("Check the fictional relay");
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  await expect(state(page)).toHaveText("Off");
  await expect(heading(page)).toBeFocused();

  await tool(page, "Preview").click();
  await button(page, "Run preview").click();
  const preview = page.getByRole("region", { name: "Preview results" });
  await expect(preview.locator(".rule-steps > li")).toHaveCount(5);
  await expect(preview).toContainText("Would apply: Show a notice");
  await capture(page, "preview-1440");
  await backLink(page).click();
  await expect(tool(page, "Preview")).toBeFocused();
  await tool(page, "Activity").click();
  await expect(button(page, "Acted")).toBeVisible();
  await expect(page.locator("#main")).toContainText("No activity yet");
  await backLink(page).click();
  await expect(tool(page, "Activity")).toBeFocused();

  // A rule that sends nothing needs no review.
  await runSwitch(page).click();
  await expect(announced(page)).toHaveText("Rule turned on.");
  await expect(state(page)).toHaveText("On");
  await backLink(page).click();
  await expect(
    rulesList(page).getByRole("link", { name: SCHEDULED }),
  ).toContainText("Runs next");
});

test("starts from a template, keeps the draft across pages, and deletes the rule", async ({
  page,
}) => {
  await page.goto("/rules/new");
  await startRule(page, "React to test and ping messages");
  await expect(page.locator("#page-heading")).toBeFocused();
  await field(page, "Rule name").fill("Answer fictional pings");
  await moveTo(page, "/nodes");
  await expect(page.locator("#page-heading")).toHaveText("All radios");
  await page.goBack();
  await expect(field(page, "Rule name")).toHaveValue("Answer fictional pings");

  await chooseNetwork(page);
  await button(page, "Save rule").click();
  await expect(page).toHaveURL(/\/rules\/[0-9a-f-]{36}(?:\/edit)?$/);
  if (page.url().endsWith("/edit")) {
    await expect(announced(page)).toContainText("Rule saved. Correct");
    await backLink(page).click();
    await expect(tool(page, "Edit rule")).toBeFocused();
  } else await expect(heading(page)).toBeFocused();
  await expect(page.locator("#page-heading")).toHaveText(
    "Answer fictional pings",
  );
  await capture(page, "editor-1440");
  await expectAccessible(page);

  await button(page, "Delete rule").click();
  const dialog = page.getByRole("dialog", {
    name: "Delete Answer fictional pings?",
  });
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(button(page, "Delete rule")).toBeFocused();
  await button(page, "Delete rule").click();
  await dialog
    .getByRole("button", { name: "Delete rule", exact: true })
    .click();
  await expect(page).toHaveURL(/\/rules$/);
  await expect(heading(page)).toBeFocused();
  await expect(announced(page)).toHaveText("Rule deleted.");
  await expect(page.locator("#main")).not.toContainText(
    "Answer fictional pings",
  );
});

test("reviews estimated airtime before a rule can transmit", async ({
  page,
}) => {
  const service = new RuleService();
  await openRule(page, service);
  await runSwitch(page).click();
  const dialog = page.getByRole("dialog", {
    name: /^Turn on Trace fictional ridge/,
  });
  await expect(dialog).toContainText("transmit without asking you again");
  await expect(dialog).toContainText("At most 48 a day");
  await expect(dialog).toContainText(
    "About 21% of your daily airtime limit (91.2 s of 432 s)",
  );
  await expect(button(page, "Cancel")).toBeFocused();
  await capture(page, "enable-review-1440");
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect(runSwitch(page)).toBeFocused();
  expect(service.writes).toEqual([]);

  await runSwitch(page).click();
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(announced(page)).toHaveText("Rule turned on.");
  expect(service.writes).toMatchObject([
    { call: "enable", body: { revision: 3 }, key: expect.any(String) },
  ]);

  await expect(runSwitch(page)).toBeFocused();
  await runSwitch(page).click();
  await expect(state(page)).toHaveText("Off");
  await expect(runSwitch(page)).toBeFocused();
  await expect(announced(page)).toHaveText(
    "Rule turned off. Waiting requests were canceled.",
  );
  expect(service.writes.map(({ call }) => call)).toEqual(["enable", "disable"]);
  expect(new Set(service.writes.map(({ key }) => key)).size).toBe(2);
});

test("decides from the draft whether enabling needs a review", async ({
  page,
}) => {
  const service = new RuleService();
  const running = {
    ...service.summary,
    status: "enabled" as const,
    active_version: 1,
    draft_changed: true,
  };
  // The running version only shows notices, and the draft adds a request.
  service.summary = { ...running, transmits: false };
  await openRule(page, service);
  await button(page, "Run saved changes").click();
  const dialog = page.getByRole("dialog", {
    name: /^Turn on Trace fictional ridge/,
  });
  await expect(dialog).toContainText("transmit without asking you again");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  expect(service.writes).toEqual([]);

  // The running version sends requests, and the draft no longer does.
  service.summary = { ...running, transmits: true };
  service.draft = {
    ...service.draft,
    actions: [{ kind: "notify", title: "Fictional", severity: "info" }],
  };
  await page.reload();
  await button(page, "Run saved changes").click();
  await expect(announced(page)).toHaveText("Rule turned on.");
  await expect(dialog).not.toBeVisible();
  await expect(heading(page)).toBeFocused();
});

test("previews only nodes and sources of the selected network", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const snapshot = (await response.json()) as Snapshot;
    const names = [
      [NETWORK, "ridge", "Ridge"],
      [NETWORK, "valley", "Valley"],
      [OTHER_NETWORK, "harbor", "Harbor"],
    ] as const;
    const protocol = "meshtastic";
    await route.fulfill({
      response,
      json: {
        ...snapshot,
        links: [],
        nodes: names.map(([network_id, id, name]) => ({
          id: `node-${id}`,
          name: `${name} node`,
          network_id,
          protocol,
          source_id: `radio-${id}`,
          watched: false,
        })),
        sources: names.map(([network_id, id, name]) => ({
          id: `radio-${id}`,
          name: `${name} radio`,
          network_id,
          protocol,
          state: "connected",
          capabilities: ["observe"],
        })),
      } satisfies Snapshot,
    });
  });
  const service = new RuleService();
  service.networks.push({
    id: OTHER_NETWORK,
    name: "Other network",
    protocol: "meshtastic",
  });
  service.draft = {
    ...service.draft,
    trigger: { kind: "message", channels: [0] },
    actions: [{ kind: "tapback", emoji: "👍" }],
  };
  const requests: Array<{ samples: Array<Record<string, unknown>> }> = [];
  await openRule(page, service);
  await page.route("**/api/v1/rules/preview", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({
      json: {
        airtime_after_ms: 0,
        airtime_before_ms: 0,
        unknown_nodes: [],
        steps: [
          {
            at: "2026-12-24T12:00:00Z",
            label: "The same person writes again",
            outcome: "skipped",
            reason: "cooldown",
            plan: {
              outcome: "skipped",
              reason: "cooldown",
              next_at: "2026-12-24T12:05:00Z",
            },
          },
        ],
      } satisfies RulePreview,
    });
  });
  await preview(page);
  const heard = field(page, "Heard by");
  await expect(heard.locator("option")).toHaveText([
    "Ridge radio",
    "Valley radio",
  ]);
  await heard.selectOption("radio-valley");
  await field(page, "Message from").fill("Valley");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await backLink(page).click();
  await edit(page);
  await field(page, "Mesh group").selectOption(OTHER_NETWORK);
  await openAdvanced(page);
  await expect(
    page.getByRole("group", { name: "Only these connections" }),
  ).toHaveCount(0);
  await backLink(page).click();
  await preview(page);
  await expect(heard).toHaveValue("radio-harbor");
  await expect(field(page, "Message from")).toHaveValue(/Harbor/);

  const results = page.getByRole("region", { name: "Preview results" });
  await expect(results).toContainText("The cooldown is still active.");
  await expect(results).toContainText("Can run again");
  expect(requests.map(({ samples }) => samples[0])).toMatchObject([
    { node_id: "node-ridge", receptions: [{ source_id: "radio-ridge" }] },
    { node_id: "node-harbor", receptions: [{ source_id: "radio-harbor" }] },
  ]);

  // The button in the panel checks the definition as "Preview" does.
  service.check = {
    ...check,
    issues: [{ path: "actions.0.emoji", code: "invalid_tapback" }],
  };
  await button(page, "Run preview again").click();
  await expect(page.locator("#main")).toContainText(
    "Fix this rule before you preview",
  );
  await expect(page.getByRole("link", { name: "Edit rule" })).toBeVisible();
  expect(requests).toHaveLength(2);
});

test("shows a source problem even when the network has no source", async ({
  page,
}) => {
  const service = new RuleService();
  service.check = {
    ...check,
    issues: [{ path: "scope.source_ids", code: "direct_radio_required" }],
  };
  await openRule(page, service);
  const sources = page.getByRole("group", {
    name: "Only these connections",
  });
  await expect(sources).not.toBeVisible();
  await edit(page);
  await button(page, "Save changes").click();
  await expect(sources).toBeFocused();
  await expect(sources).toContainText(
    "This mesh group has no Meshtastic connections.",
  );
  await expect(sources).toHaveAccessibleDescription(
    /Select at least one connected radio/,
  );
  await expectAccessible(page);
});

// The real service decides whether it accepts the deepest tree that the editor builds.
test("offers no condition that is nested deeper than the service accepts", async ({
  page,
}) => {
  await page.goto("/rules/new");
  await startRule(page);
  await field(page, "Rule name").fill("Fictional nested rule");
  await chooseNetwork(page);
  await field(page, "Text of the notice").fill("Fictional notice");
  await button(page, "Add a condition").click();
  await button(page, "Add a group").click();
  const group = page.getByRole("listitem", { name: "group 2", exact: true });
  await group.getByRole("button", { name: /^Add a group/ }).click();
  const deepest = group.getByRole("listitem", {
    name: "nested group 2",
    exact: true,
  });
  await expect(deepest).toBeVisible();
  await expect(
    deepest.getByRole("button", { name: /^Add a group/ }),
  ).toHaveCount(0);
  for (const name of ["Must not match", "Group must not match"])
    await expect(deepest.getByLabel(name, { exact: true })).toBeDisabled();
  await expect(
    deepest.getByLabel("Must not match", { exact: true }),
  ).toHaveAccessibleDescription(/nested 4 levels deep/);
  await group.getByLabel("Must not match", { exact: true }).first().check();
  await expect(
    page.getByLabel("Group must not match", { exact: true }).last(),
  ).toBeDisabled();
  // Conditions without a pattern stay incomplete, which only an enabled rule may not be.
  await button(page, "Save rule").click();
  await expect(announced(page)).toContainText("Rule saved.");

  // A negated group uses one level, so nothing can be nested inside it any more.
  await deepest
    .getByRole("button", { name: "Remove nested group 2", exact: true })
    .click();
  await group.getByLabel("Must not match", { exact: true }).uncheck();
  await page.getByLabel("Group must not match", { exact: true }).check();
  await expect(group.getByRole("button", { name: /^Add a group/ })).toHaveCount(
    0,
  );
  await button(page, "Save changes").click();
  await expect(announced(page)).toContainText("Rule saved.");
  await backLink(page).click();
  await button(page, "Delete rule").click();
  await page
    .getByRole("dialog", { name: "Delete Fictional nested rule?" })
    .getByRole("button", { name: "Delete rule", exact: true })
    .click();
  await expect(page).toHaveURL(/\/rules$/);
});

test("adds no condition to an empty group at the deepest level", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  await openAdvanced(page);
  await jsonLink(page).click();
  const json = field(page, "Definition as JSON");
  const nested = [1, 2, 3].reduce<Record<string, unknown>>(
    (inner) => ({ kind: "group", match: "all", items: [inner] }),
    { kind: "group", match: "all", items: [] },
  );
  await expect(json).toHaveValue(/Trace fictional ridge/);
  await json.fill(JSON.stringify({ ...service.draft, conditions: nested }));
  await applyJson(page);
  const add = page.getByRole("button", {
    name: "Add a condition",
    exact: true,
  });
  await expect(add).toHaveCount(4);
  await expect(add.first()).toBeDisabled();
  await expect(add.first()).toHaveAccessibleDescription(
    /nothing fits in this group/,
  );
  await expect(add.nth(1)).toBeEnabled();
});

test("explains why automation cannot be resumed", async ({ page }) => {
  await withPermissions(page, ["observe:read", "rules:manage"]);
  const service = new RuleService();
  service.settings = {
    ...service.settings,
    automation_paused: true,
    clock_paused_at: "2026-12-24T12:00:00Z",
  };
  await service.install(page);
  await page.goto("/rules");
  for (const name of ["Resume every rule", "Continue from the current time"]) {
    await expect(button(page, name)).toBeDisabled();
    await expect(button(page, name)).toHaveAccessibleDescription(
      "Only an account that can send radio commands can resume automation.",
    );
  }
});

test("does not offer the review while the rule or the account is not ready", async ({
  page,
}) => {
  const service = new RuleService();
  service.check = {
    ...check,
    issues: [
      { path: "actions.0.channel_index", code: "invalid_channel_index" },
    ],
  };
  await openRule(page, service);
  await expect(runSwitch(page)).toHaveCount(0);
  await expect(page.locator("#main")).toContainText("Finish before turning on");
  await edit(page);
  await button(page, "Save changes").click();
  await expect(field(page, "Channel")).toBeFocused();
  await expect(field(page, "Channel")).toHaveAttribute("aria-invalid", "true");
  service.check = { ...check, missing_permissions: ["radio:command"] };
  await page.goto(`/rules/${RULE}`);
  await expect(page.locator("#main")).toContainText(
    "Your account needs permission to send radio commands.",
  );
  await expect(runSwitch(page)).toHaveCount(0);
  await expect(page.getByRole("dialog")).not.toBeVisible();
  expect(service.writes.map(({ call }) => call)).toEqual(["save"]);
});

test("shows what each run decided and why, with older runs on request", async ({
  page,
}) => {
  const service = new RuleService();
  service.summary = {
    ...service.summary,
    status: "enabled",
    active_version: 1,
    unmatched: 14,
    unmatched_at: "2026-12-24T12:29:00Z",
    unmatched_reason: "no_match",
  };
  await openRule(page, service);
  await tool(page, "Activity").click();
  const history = page.locator(".rules-page");
  const entries = history.locator(".rule-activity-list > li");
  await expect(entries).toHaveCount(2);
  await expect(history).toContainText("14 events did not match.");
  await expect(entries.nth(0)).toContainText("Sent: Traceroute");
  await expect(history).not.toContainText("fictional-command-7");
  await entries.nth(0).locator("summary").click();
  await expect(entries.nth(0).locator("summary")).toBeFocused();
  await entries.nth(1).locator("summary").click();
  await expect(entries.nth(1)).toContainText(
    "the airtime limit of the sending radio is reached",
  );
  await expect(entries.nth(1)).toContainText("Can run again");
  await capture(page, "history-1440");
  await expectAccessible(page);

  await button(page, "Load older runs").click();
  await expect(entries).toHaveCount(3);
  await expect(entries.nth(2)).toContainText("Combined history");
  await expect(entries.nth(2)).toContainText("12 runs");
  await entries
    .nth(0)
    .getByRole("button", { name: "Show rule version 1" })
    .click();
  await expect(entries.nth(0).locator("pre")).toContainText('"traceroute"');
  await expect(entries.nth(1).locator("pre")).toHaveCount(0);
  await expect(entries.nth(2).locator("pre")).toHaveCount(0);
  const hide = entries
    .nth(0)
    .getByRole("button", { name: "Hide rule version 1" });
  await expect(hide).toHaveAttribute("aria-expanded", "true");
  await hide.click();
  await expect(history.locator("pre")).toHaveCount(0);
});

test("retries the first run history read in place", async ({ page }) => {
  const service = new RuleService();
  await openRule(page, service);
  let works = false;
  await page.route(`**/api/v1/rules/${RULE}/runs*`, (route) =>
    works
      ? route.fallback()
      : problem(route, 503, "unavailable", "Run history could not be read."),
  );
  await tool(page, "Activity").click();
  const history = page.locator(".rules-page");
  await expect(history.getByRole("alert")).toHaveText(
    "Run history could not be read.",
  );
  works = true;
  await history.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(history.locator(".rule-activity-list > li")).toHaveCount(2);
  await expect(history.getByRole("alert")).toHaveCount(0);
});

test("shows Save while typing a threshold and preserves its original precision", async ({
  page,
}) => {
  const service = new RuleService();
  service.draft.trigger = {
    kind: "threshold",
    metric: "battery_level",
    direction: "below",
    value: 0.2000000012,
    clear_value: 0.25,
  };
  await openEditor(page, service);
  const limit = field(page, "Limit (%)");
  await expect(limit).toHaveValue("20");
  await limit.press("End");
  await limit.pressSequentially(".5");
  await expect(limit).toBeFocused();
  await expect(limit).toHaveValue("20.5");
  await expect(button(page, "Save changes")).toBeVisible();
  await limit.fill("20");
  await expect(button(page, "Discard changes")).toHaveCount(0);
  await expect(button(page, "Save changes")).toBeVisible();
  await field(page, "Rule name").fill("Watch the battery");
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  expect(service.draft.trigger).toMatchObject({ value: 0.2000000012 });
});

test("keeps the unit while typing and waits for a complete duration before saving", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  const every = field(page, "Every");
  const unit = field(page, "Every: unit");
  await expect(every).toHaveValue("30");
  await every.press("End");
  await every.pressSequentially(".5");
  await expect(every).toBeFocused();
  await expect(every).toHaveValue("30.5");
  await expect(unit).toHaveValue("60");
  await expect(button(page, "Save changes")).toBeVisible();
  await every.press("e");
  await button(page, "Save changes").click();
  await expect(every).toBeFocused();
  await every.fill("30.5");
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  expect(service.writes.map(({ call }) => call)).toEqual(["save"]);
  expect(service.draft.trigger).toMatchObject({ every_seconds: 1830 });
});

test("keeps edits when another session saves a different draft", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  await field(page, "Rule name").fill("My fictional edit");
  service.draft = definition("Their fictional edit");
  service.summary = {
    ...service.summary,
    name: service.draft.name,
    revision: 4,
  };
  await moveTo(page, "/nodes");
  await expect(page.locator("#page-heading")).toHaveText("All radios");
  await page.goBack();
  await expect(page.locator(".rule-editor")).toContainText(
    "This rule changed elsewhere",
  );
  await expect(field(page, "Rule name")).toHaveValue("My fictional edit");
  await expect(button(page, "Save changes")).toBeDisabled();

  // The conflict belongs to that rule only.
  await backLink(page).click();
  await backLink(page).click();
  await page.getByRole("link", { name: "New rule", exact: true }).click();
  await startRule(page);
  await expect(button(page, "Save rule")).toBeEnabled();
  await expect(page.locator(".rule-editor")).not.toContainText(
    "This rule changed elsewhere",
  );
  await moveTo(page, `/rules/${RULE}/edit`);
  await expect(button(page, "Save changes")).toBeDisabled();
  await button(page, "Discard changes").click();
  await page
    .getByRole("dialog", { name: "Discard your changes?" })
    .getByRole("button", { name: "Discard changes", exact: true })
    .click();
  await expect(field(page, "Rule name")).toHaveValue("Their fictional edit");
  await expect(button(page, "Discard changes")).toHaveCount(0);
  expect(service.writes).toEqual([]);
});

test("keeps a draft through an expired session and a failed save", async ({
  page,
}) => {
  await allowReauthentication(page);
  const service = new RuleService();
  await openEditor(page, service);
  await field(page, "Rule name").fill("Edited before expiry");
  let answer: "expired" | "refused" | "pass" = "expired";
  await page.route(`**/api/v1/rules/${RULE}`, (route) => {
    if (route.request().method() !== "PUT" || answer === "pass")
      return route.fallback();
    return answer === "expired"
      ? problem(route, 401, "unauthenticated", "Sign in again.")
      : problem(route, 503, "unavailable", "Try again in a moment.");
  });
  await button(page, "Save changes").click();
  await reauthenticate(page);
  await expect(field(page, "Rule name")).toHaveValue("Edited before expiry");
  answer = "refused";
  await button(page, "Save changes").click();
  await expect(page.locator(".rule-editor > [role='alert']")).toHaveText(
    "Try again in a moment.",
  );
  await expect(button(page, "Save changes")).toBeFocused();
  answer = "pass";
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  await expect(state(page)).toHaveText("Off");
  expect(service.draft.name).toBe("Edited before expiry");
});

test("edits nested conditions, actions, and the definition with the keyboard", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  await button(page, "Add a condition").focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await expect(button(page, "Add a group")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("listitem", { name: "nested condition 1", exact: true }),
  ).toBeVisible();
  await expect(field(page, "Group must not match")).not.toBeChecked();
  await page
    .getByRole("listitem", { name: "condition 1", exact: true })
    .getByLabel("Must not match")
    .check();
  await button(page, "Add action").click();
  await field(page, "Text of the notice").fill("Fictional notice");
  await openAdvanced(page);
  await jsonLink(page).click();
  const json = field(page, "Definition as JSON");
  await expect(json).toHaveValue(/"Fictional notice"/);
  await json.fill("{");
  await button(page, "Apply JSON to the form").click();
  await expect(json).toHaveAccessibleDescription("Enter valid JSON.");
  await button(page, "Reset JSON").click();
  await json.fill(
    (await json.inputValue()).replace("Fictional notice", "Edited as JSON"),
  );
  await applyJson(page);
  await expect(field(page, "Text of the notice")).toHaveValue("Edited as JSON");
  await capture(page, "conditions-1440");
  await expectAccessible(page);
  await button(page, "Save changes").click();
  await expect(announced(page)).toHaveText("Rule saved.");
  expect(service.draft).toMatchObject({
    conditions: { items: [{ kind: "not" }, { kind: "group", match: "any" }] },
    actions: [{ kind: "request" }, { kind: "notify" }],
  });
  await edit(page);
  // Focus stays in the list that lost an entry.
  await button(page, "Remove group 2").click();
  await expect(button(page, "Remove condition 1")).toBeFocused();
  await button(page, "Remove action 1").click();
  await expect(button(page, "Add action")).toBeFocused();
  await expect(page.locator(".rule-form .rule-item")).toHaveCount(2);
  await button(page, "Remove condition 1").click();
  await expect(button(page, "Add a condition")).toBeFocused();
  await field(page, "Do this").selectOption("request");
  await field(page, "Which radio").selectOption("nodes");
  await field(page, "Selected radios").fill("fictional-node");
  await page.keyboard.press("Enter");
  await button(page, "Remove radio fictional-node").click();
  await expect(button(page, "Add radio")).toBeFocused();
});

test("pauses every rule and changes the airtime budgets", async ({ page }) => {
  const service = new RuleService();
  service.settings.usage.push({
    kind: "radio",
    id: "!0a000001",
    name: "Fictional ridge radio",
    used_ms: 5700,
    budget_ms: 18_000,
  });
  await service.install(page);
  await page.goto("/rules");
  const advanced = await openAdvanced(page);
  await button(page, "Pause every rule").click();
  await expect(page.locator("#main")).toContainText("Every rule is paused");
  await expect(page.locator("#main")).toContainText(
    "Requests that waited were canceled.",
  );
  // The button is now in the notice, above the rules.
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(button(page, "Resume every rule")).toBeVisible();
  await expect(
    advanced.getByRole("progressbar", {
      name: "Mesh group: Fictional network",
    }),
  ).toBeVisible();
  await expect(
    advanced.getByRole("progressbar", { name: "Radio: Fictional ridge radio" }),
  ).toBeVisible();
  await field(page, "Each radio may send for (seconds an hour)").fill("30");
  // An unsaved budget stays while a rule is open.
  await page.getByRole("link", { name: "New rule", exact: true }).click();
  await backLink(page).click();
  await expect(
    field(page, "Each radio may send for (seconds an hour)"),
  ).toHaveValue("30");
  await button(page, "Save limits").click();
  await expect(
    page.locator("form.rule-budgets").getByRole("status"),
  ).toHaveText("Limits saved.");
  expect(service.settings).toMatchObject({
    automation_paused: true,
    source_budget_ms: 30_000,
    network_budget_ms: 36_000,
  });
  await capture(page, "automation-1440");
  await expectAccessible(page);
});

test("shows an airtime budget save error beside its button", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const service = new RuleService();
  await service.install(page);
  let writes = 0;
  await page.route("**/api/v1/rules/settings", (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    writes += 1;
    return problem(
      route,
      500,
      "unavailable",
      "Could not save airtime budgets. Try again.",
    );
  });
  await page.goto("/rules");
  const advanced = await openAdvanced(page);
  const form = page.locator("form.rule-budgets");
  const saveBudgets = button(page, "Save limits");
  const formBox = await form.boundingBox();
  const buttonBox = await saveBudgets.boundingBox();
  expect(buttonBox?.width ?? 0).toBeLessThan(formBox?.width ?? 0);
  await page.setViewportSize({ width: 390, height: 780 });
  const radioBudget = field(page, "Each radio may send for (seconds an hour)");
  await expect(radioBudget).toHaveAccessibleDescription(/short messages/);
  await radioBudget.fill("");
  await saveBudgets.click();
  await expect(radioBudget).toHaveValue("");
  expect(writes).toBe(0);
  await expect(form.getByRole("alert")).toHaveCount(0);
  await radioBudget.fill("30");
  await saveBudgets.click();
  const error = form.getByRole("alert");
  await expect(error).toHaveText("Could not save airtime budgets. Try again.");
  expect(writes).toBe(1);
  await expect(error).toBeInViewport();
  await expect(
    page.getByText("Could not save airtime budgets. Try again.", {
      exact: true,
    }),
  ).toHaveCount(1);
  await advanced.locator("summary").click();
  await expect(
    page.getByText("Could not save airtime budgets. Try again.", {
      exact: true,
    }),
  ).toBeVisible();
});

test("turns rules on and off in the list, and asks before one can transmit", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  await page.goto("/rules");
  const rule = page.getByRole("switch", { name: "Run Trace fictional ridge" });
  await expect(rule).not.toBeChecked();
  await rule.click();
  const dialog = page.getByRole("dialog", {
    name: /^Turn on Trace fictional ridge/,
  });
  await expect(dialog).toContainText("At most 48 a day");
  await expect(rule).not.toBeChecked();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(rule).toBeFocused();
  expect(service.writes).toEqual([]);

  await rule.click();
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(rule).toBeChecked();
  await rule.click();
  await expect(rule).not.toBeChecked();
  await expect(rule).toBeFocused();
  await rule.click();
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(rule).toBeChecked();
  expect(service.writes).toMatchObject([
    { call: "enable", body: { revision: 3 }, key: expect.any(String) },
    { call: "disable", body: { revision: 4 } },
    { call: "enable", body: { revision: 5 } },
  ]);
  expect(new Set(service.writes.map(({ key }) => key)).size).toBe(3);
});

test("keeps the turn-on question on its page and pins the version it showed", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  await page.goto("/rules");
  const rule = page.getByRole("switch", { name: "Run Trace fictional ridge" });
  const dialog = page.getByRole("dialog", { name: /^Turn on / });
  let release = (): void => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    `**/api/v1/rules/${RULE}`,
    async (route) => {
      await released;
      await route.fallback();
    },
    { times: 1 },
  );
  const asked = page.waitForRequest(`**/api/v1/rules/${RULE}`);
  await rule.click();
  await asked;
  await page.getByRole("link", { name: "New rule", exact: true }).click();
  await expect(startEmpty(page)).toBeVisible();
  const answered = page.waitForResponse(`**/api/v1/rules/${RULE}`);
  release();
  await answered;
  await page.goBack();
  await expect(rule).toBeEnabled();
  await expect(dialog).not.toBeVisible();

  // An open question does not come back after the person left the list.
  await rule.click();
  await expect(dialog).toBeVisible();
  await page.goForward();
  await expect(startEmpty(page)).toBeVisible();
  await expect(dialog).not.toBeVisible();
  await page.goBack();
  await expect(rule).toBeEnabled();
  await expect(dialog).not.toBeVisible();

  // Someone else saves another version while the question is open.
  await openRule(page, service);
  await page.route(`**/api/v1/rules/${RULE}/enable`, async (route) => {
    if (route.request().postDataJSON().revision === service.summary.revision)
      return route.fallback();
    await problem(route, 409, "revision_conflict", "The rule changed.");
  });
  await runSwitch(page).click();
  await expect(dialog).toContainText("At most 48 a day");
  service.summary = { ...service.summary, revision: 9 };
  const reread = page.waitForResponse(`**/api/v1/rules/${RULE}`);
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await reread;
  await dialog.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(page.locator(".rules-page [role='alert']")).toHaveText(
    "The rule changed.",
  );
  expect(service.writes).toEqual([]);
});

test("opens a rule that is not ready, and turns on a quiet one at once", async ({
  page,
}) => {
  const service = new RuleService();
  service.check = {
    ...check,
    issues: [
      { path: "actions.0.channel_index", code: "invalid_channel_index" },
    ],
  };
  await service.install(page);
  await page.goto("/rules");
  const rule = page.getByRole("switch", { name: "Run Trace fictional ridge" });
  await rule.click();
  await expect(page).toHaveURL(new RegExp(`/rules/${RULE}$`));
  await expect(page.locator("#main")).toContainText("Finish before turning on");
  expect(service.writes).toEqual([]);

  service.check = check;
  service.summary = { ...service.summary, transmits: false };
  service.draft.actions = [
    { kind: "notify", title: "Quiet", severity: "info" },
  ];
  await page.goto("/rules");
  await rule.click();
  await expect(rule).toBeChecked();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  expect(service.writes.map(({ call }) => call)).toEqual(["enable"]);
});

test("counts what needs a look, lists it, and dismisses a notice", async ({
  page,
}) => {
  const service = new RuleService();
  service.attention = [
    item(),
    item({
      id: "source:fictional",
      kind: "source",
      title: "A connection stopped",
      can_acknowledge: false,
      count: 1,
      node_id: null,
      node_name: null,
      rule_id: null,
      rule_name: null,
      source_id: "fictional-radio",
      source_name: "Fictional radio",
    }),
  ];
  await service.install(page);
  await page.goto("/map");
  await expect(alertIndicator(page)).toHaveAccessibleName(
    "Alerts, 2 need a look",
  );
  await expect(alertIndicator(page)).toContainText("Alerts");
  await expect(alertIndicator(page)).toContainText("2");
  await alertIndicator(page).click();
  await expect(
    page.getByRole("link", { name: "Open connections" }),
  ).toBeVisible();
  await capture(page, "attention-1440", false);
  await expectAccessible(page);
  await button(page, "Dismiss: Fixture Ridge is silent, Fixture Ridge").click();
  await expect(
    button(page, "Dismiss: Fixture Ridge is silent, Fixture Ridge"),
  ).toHaveCount(0);
  await expect(page.locator("#page-heading")).toBeFocused();
  await backLink(page).click();
  await expect(alertIndicator(page)).toHaveAccessibleName(
    "Alerts, 1 needs a look",
  );
  await expect(alertsRow(page)).toContainText("1 needs a look");

  await page.setViewportSize({ width: 360, height: 800 });
  await openSettings(page, "Alerts");
  await expect(page.locator(".attention-list")).toContainText(
    "A connection stopped",
  );
  await capture(page, "attention-360", false);
  await expectAccessible(page);
});

test("lists an identity alert under its radio and opens the public key review", async ({
  page,
}) => {
  const service = new RuleService();
  service.attention = [
    item({
      id: "identity:barn",
      kind: "identity",
      title: "Public key needs review",
      reason: "identity_review_needed",
      node_id: "barn",
      node_name: "Barn",
      can_acknowledge: false,
      rule_id: null,
      rule_name: null,
      count: 1,
    }),
  ];
  await serveOne(page);
  await mockKey(page);
  await service.install(page);
  await page.goto("/nodes");
  await page.getByRole("radio", { name: /^Radios that need a look/ }).check();
  await expect(page.getByRole("list", { name: "Radios" })).toContainText(
    "Public key needs review",
  );
  await page.goto("/map");
  await alertIndicator(page).click();
  const notice = page.getByRole("list", { name: "Needs a look" });
  await expect(notice).toContainText("Barn");
  await notice.getByRole("button", { name: "Open radio: Barn" }).click();
  await expect(page).toHaveURL(/selected=barn&selected_page=key/);
  await expect(page.locator("#main")).toContainText("two different keys");
  await expectAccessible(page);
});

test("says that attention is unknown until a read succeeds", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new RuleService();
  service.attention = [item()];
  await service.install(page);
  /** Reads wait here for an answer. Null holds them, and a boolean answers all. */
  let works: boolean | null = null;
  const waiting: Array<() => void> = [];
  const answer = (value: boolean): void => {
    works = value;
    for (const resume of waiting.splice(0)) resume();
  };
  const held = async (): Promise<void> => {
    await expect.poll(() => waiting.length).toBeGreaterThan(0);
  };
  await page.route("**/api/v1/attention", async (route) => {
    if (works === null)
      await new Promise<void>((resolve) => waiting.push(resolve));
    if (works) await route.fallback();
    else await problem(route, 503, "unavailable", "Attention is unavailable.");
  });
  await page.goto("/settings");
  await held();
  await expect(alertsRow(page)).toContainText("Loading");
  await openSettings(page, "Alerts");
  await expect(page.locator("#main")).toContainText("Loading alerts…");
  answer(false);
  await expect(page.locator("#main")).toContainText(
    "Attention is unavailable.",
  );
  await expect(page.locator("#main")).not.toContainText("Nothing needs a look");
  await backLink(page).click();
  await expect(alertsRow(page)).toContainText("Could not load");
  await expect(alertIndicator(page)).toHaveAccessibleName(
    "Alerts, could not load",
  );

  answer(true);
  await refreshObservations(page);
  await expect(alertIndicator(page)).toHaveAccessibleName(
    "Alerts, 1 needs a look",
  );

  answer(false);
  await refreshObservations(page);
  await expect(alertIndicator(page)).toHaveAccessibleName(
    "Alerts, 1 needs a look, could not update",
  );
  await expectAccessible(page);
});

for (const [name, width, height] of [
  ["360", 360, 800],
  ["zoom-200", 720, 500],
] as const)
  test(`reflows the list, the editor, and the preview at ${name}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    const service = new RuleService();
    await service.install(page);
    await page.goto("/rules");
    await expect(rulesList(page).getByRole("link")).toBeVisible();
    await capture(page, `list-${name}`);
    await expectAccessible(page);
    await rulesList(page).getByRole("link").click();
    await expect(page.locator("h1#page-heading")).toBeFocused();
    await edit(page);
    expect(await clippedSelects(page)).toEqual([]);
    await capture(page, `editor-${name}`);
    await expectAccessible(page);

    await backLink(page).click();
    await expect(tool(page, "Edit rule")).toBeFocused();
    await tool(page, "Preview").focus();
    await page.keyboard.press("Enter");
    await expect(heading(page)).toBeFocused();
    await expect(
      page.getByRole("region", { name: "Preview results" }),
    ).toContainText("Dry run.");
    await expectAccessible(page);
    await backLink(page).click();
    await expect(tool(page, "Preview")).toBeFocused();
    await backLink(page).click();
    await expect(rulesList(page).getByRole("link")).toBeFocused();
  });

test("reads no rules for an account that cannot manage them", async ({
  page,
}) => {
  let reads = 0;
  await page.route(/\/api\/v1\/(rules|alerts)/, (route) => {
    reads += 1;
    return route.fallback();
  });
  await withPermissions(page, ["observe:read"]);
  await page.route("**/api/v1/attention", (route) =>
    route.fulfill({
      json: {
        items: [
          item(),
          item({
            id: "notice-2",
            title: "Fictional schedule notice",
            node_id: null,
            node_name: null,
          }),
        ],
        total: 2,
        alerts_offer: false,
      },
    }),
  );
  await page.goto("/rules");
  await expect(page.locator("main")).toContainText(
    "This page needs an account that can change rules and alerts.",
  );
  // Alerts lead only to pages that this account can use.
  await openSettings(page, "Alerts");
  const items = page.locator(".attention-list").getByRole("listitem");
  await expect(items).toHaveCount(2);
  await expect(items.getByRole("link")).toHaveCount(0);
  await expect(items.getByRole("button")).toHaveText(["Open radio"]);
  await expect(page.getByRole("switch")).toHaveCount(0);
  await page.goto("/settings/alerts/new");
  await expect(page.locator("#main")).toContainText(
    "This page needs an account that can add alerts.",
  );
  expect(reads).toBe(0);
});

test("keeps form edits through preview and asks only about unapplied JSON", async ({
  page,
}) => {
  const service = new RuleService();
  await openEditor(page, service);
  await field(page, "Rule name").fill("Keep this name");
  await backLink(page).click();
  await expect(tool(page, "Edit rule")).toBeFocused();
  await expect(tool(page, "Edit rule")).toContainText("Has unsaved changes");
  await tool(page, "Preview").click();
  await expect(page.locator(".rules-page")).toContainText("Keep this name");
  await backLink(page).click();
  await runSwitch(page).click();
  await expect(field(page, "Rule name")).toHaveValue("Keep this name");
  await openAdvanced(page);
  await jsonLink(page).click();
  await expect(heading(page)).toBeFocused();
  const json = field(page, "Definition as JSON");
  await json.fill("{");
  await backLink(page).click();
  await expect(button(page, "Cancel")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(json).toHaveValue("{");
  await button(page, "Reset JSON").click();
  await expect(json).toBeFocused();
  await expect(json).toHaveValue(/Keep this name/);
  await json.fill("discard");
  await page.goBack();
  await button(page, "Discard JSON").click();
  await expect(jsonLink(page)).toBeFocused();
  await expect(field(page, "Rule name")).toHaveValue("Keep this name");

  // Forward asks as well, stays on Cancel, and then goes forward.
  await jsonLink(page).click();
  await expect(json).toBeVisible();
  await backLink(page).click();
  await page.goBack();
  await expect(json).toBeVisible();
  await json.fill("discard");
  await page.goForward();
  await button(page, "Cancel").click();
  await expect(json).toHaveValue("discard");
  await expect(page).toHaveURL(/\/edit\/json$/);
  await page.goForward();
  await button(page, "Discard JSON").click();
  await expect(page).toHaveURL(/\/edit$/);
  await expect(field(page, "Rule name")).toHaveValue("Keep this name");
  expect(service.writes).toEqual([]);
});

test("saves a new rule once when a person leaves before the answer", async ({
  page,
}) => {
  const keys: (string | undefined)[] = [];
  await page.route("**/api/v1/rules", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    keys.push(route.request().headers()["idempotency-key"]);
    await problem(route, 503, "unavailable", "Try again.");
  });
  await page.goto("/rules/new");
  await startRule(page);
  await field(page, "Rule name").fill("Fictional double save");
  await button(page, "Save rule").click();
  await backLink(page).click();
  await page.getByRole("link", { name: "Continue your unsaved rule" }).click();
  await expect(field(page, "Rule name")).toHaveValue("Fictional double save");
  await button(page, "Save rule").click();
  await expect.poll(() => keys.length).toBe(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
});

test("offers the channel when a radio names only a later one", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  await page.route("**/api/v1/rules/catalog", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: {
        ...(await response.json()),
        channels: [{ network_id: NETWORK, index: 3, name: "Fictional" }],
      },
    });
  });
  await page.goto(`/rules/${RULE}/edit`);
  await openAdvanced(page);
  await field(page, "Channel").selectOption("3");
  await button(page, "Save changes").click();
  await expect.poll(() => service.writes.length).toBe(1);
});

test("treats a paused rule as Off and deletes an enabled rule in one request", async ({
  page,
}) => {
  const service = new RuleService();
  service.summary = {
    ...service.summary,
    status: "paused",
    active_version: 1,
    draft_changed: true,
  };
  await openRule(page, service);
  await expect(state(page)).toHaveText("Off");
  await expect(runSwitch(page)).not.toBeChecked();
  await expect(button(page, "Run saved changes")).toHaveCount(0);
  await runSwitch(page).press("Space");
  await expect(button(page, "Cancel")).toBeFocused();
  await button(page, "Turn on").click();
  await expect(runSwitch(page)).toBeChecked();
  await expect(runSwitch(page)).toBeFocused();
  await button(page, "Delete rule").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("cancels any waiting requests");
  await expect(button(page, "Cancel")).toBeFocused();
  await dialog.getByRole("button", { name: "Delete rule" }).click();
  await expect(announced(page)).toHaveText("Rule deleted.");
  await expect(heading(page)).toBeFocused();
  expect(service.writes.map((item) => item.call)).toEqual(["enable", "delete"]);
});

test("filters grouped runs on the server and leaves focus on the pressed filter", async ({
  page,
}) => {
  const service = new RuleService();
  const skipped = service.recentRuns.find((run) => run.outcome === "skipped");
  if (!skipped) throw new Error("Missing skipped run");
  service.recentRuns = [...service.recentRuns, { ...skipped, id: "earlier" }];
  await openRule(page, service);
  await tool(page, "Activity").click();
  await expect(heading(page)).toBeFocused();
  const rows = page.locator(".rule-activity-item summary");
  await expect(rows).toHaveCount(2);
  await expect(rows.last()).toContainText("2 skipped");
  for (const [filter, count] of [
    ["Skipped", 2],
    ["Sent", 1],
  ] as const) {
    const choice = button(page, filter);
    const read = page.waitForRequest(
      (request) =>
        new URL(request.url()).searchParams.get("outcome") ===
        (filter === "Sent" ? "acted" : "skipped"),
    );
    await choice.press("Enter");
    await read;
    await expect(announced(page)).toContainText(`${filter}: ${count} run`);
    await expect(rows).toHaveCount(1);
    await expect(choice).toHaveAttribute("aria-pressed", "true");
    await expect(choice).toBeFocused();
  }
  await backLink(page).click();
  await expect(tool(page, "Activity")).toBeFocused();
});

for (const colorScheme of ["light", "dark"] as const) {
  test(
    "checks every rule page at 320 pixels and twice the text size in " +
      colorScheme,
    async ({ page }) => {
      test.setTimeout(120_000);
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      await page.setViewportSize({ width: 320, height: 640 });
      const service = new RuleService();
      await service.install(page);
      await page.route("**/api/v1/rules/catalog", async (route) => {
        const response = await route.fetch();
        const catalog = await response.json();
        await route.fulfill({
          response,
          json: {
            ...catalog,
            channels: [],
            radios: [{ network_id: NETWORK, id: "ridge", hop_limit: 5 }],
          },
        });
      });
      const inspect = async (name: string) => {
        await expectSimple(page);
        await expectAccessible(page);
        await capture(page, `${name}-${colorScheme}-320`);
        await expectLargeText(page);
      };
      await page.goto("/rules");
      await expect(rulesList(page)).toBeVisible();
      await inspect("rules");
      await rulesList(page).getByRole("link").click();
      await expect(runSwitch(page)).toBeVisible();
      await inspect("overview");
      await tool(page, "Activity").click();
      await expect(page.locator(".rule-activity-item")).toHaveCount(2);
      await inspect("activity");
      await backLink(page).click();
      await tool(page, "Preview").click();
      await expect(button(page, "Run preview")).toBeVisible();
      await inspect("preview");
      await backLink(page).click();
      await edit(page);
      await inspect("edit");
      await openAdvanced(page);
      await jsonLink(page).click();
      await expect(field(page, "Definition as JSON")).toBeVisible();
      await inspect("json");
      await backLink(page).click();
      await expect(jsonLink(page)).toBeFocused();
      await backLink(page).click();
      await backLink(page).click();
      await page.getByRole("link", { name: "New rule", exact: true }).click();
      await expect(startEmpty(page)).toBeVisible();
      await inspect("starting-points");
      await expect(
        page
          .getByRole("list", { name: "Rule starting points" })
          .getByRole("button"),
      ).toHaveCount(11);
      await expectAccessible(page);
      await startRule(page, "Trace a radio that is heard again");
      await expect(field(page, "Event")).toHaveValue("returned");
      await expect(
        field(page, "Not heard for: unit").locator("option:checked"),
      ).toHaveText("day");
      await expect(field(page, "Mesh group")).toHaveCount(0);
      await expect(button(page, "Add a group")).toHaveCount(0);
      await inspect("new-edit");
      const advanced = await openAdvanced(page);
      await expect(
        advanced.locator("input, select:not(.rule-duration > select)"),
      ).toHaveCount(5);
      await expect(
        field(page, "Hop limit").locator("option:checked"),
      ).toHaveText("Use radio setting (5)");
      await expectAccessible(page);
      await jsonLink(page).click();
      await expect(page).toHaveURL(/\/rules\/new\/edit\/json$/);
      await inspect("new-json");
      await backLink(page).click();
      await expect(jsonLink(page)).toBeFocused();
    },
  );
}

test("distinguishes a missing bookmarked rule from a temporary read failure", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  let missing = false;
  await page.route(`**/api/v1/rules/${RULE}`, (route) =>
    missing
      ? problem(route, 404, "rule_not_found", "Rule not found.")
      : problem(route, 503, "unavailable", "Try again in a moment."),
  );
  await page.goto(`/rules/${RULE}`);
  await expect(page.locator(".rules-page [role=alert]")).toHaveText(
    "Try again in a moment.",
  );
  missing = true;
  await button(page, "Reload rule").click();
  await expect(page.locator(".rules-page")).toContainText(
    "This rule does not exist",
  );
  await expect(runSwitch(page)).toHaveCount(0);
  await expect(button(page, "Delete rule")).toHaveCount(0);
});
