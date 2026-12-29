import { randomUUID } from "node:crypto";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Alerts,
  Network,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import {
  expectAccessible,
  expectLargeText,
  expectReflow,
  withPermissions,
} from "./page-checks";
import { item, problem, RuleService } from "./rules-mock";
import {
  backLink,
  openSettings,
  refreshObservations,
  selectionHeading,
  stopLiveUpdates,
} from "./workspace-controls";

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

const alertSwitch = (page: Page, name: RegExp) =>
  page.getByRole("switch", { name });
const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });
const heading = (page: Page) => page.locator("#page-heading");

test("adds three alerts with the first radio, and keeps one off", async ({
  page,
}) => {
  const suffix = randomUUID().slice(-8);
  const headers = () => ({
    Origin: fixtureMetadata.origin,
    "Idempotency-Key": randomUUID(),
  });
  const { request } = page;
  const networkName = `Alert network ${suffix}`;
  // An alert names its network when there are several.
  for (const name of [`Other alert network ${suffix}`, networkName]) {
    const network = (await (
      await request.post("/api/v1/networks", {
        headers: headers(),
        data: { name },
      })
    ).json()) as Network;
    const created = await request.post("/api/v1/direct/sources", {
      headers: headers(),
      data: {
        name: `Radio of ${name}`,
        network_id: network.id,
        expected_node_id: `!${randomUUID().slice(-8)}`,
        transport: "tcp",
        endpoint: "127.0.0.1",
        port: name === networkName ? 9 : 10,
        enabled: false,
      },
    });
    expect(created.status()).toBe(202);
  }

  await page.goto("/settings/alerts");
  const mine = page
    .getByRole("list", { name: "Your alerts" })
    .getByRole("listitem")
    .filter({ has: page.getByText(new RegExp(`(^| )${networkName}$`)) });
  await expect(mine.locator("strong")).toHaveText([
    "A battery runs low",
    "A radio goes quiet",
    "Your radio disconnects",
  ]);
  for (const one of await mine.getByRole("switch").all())
    await expect(one).toBeChecked();
  await expect(button(page, "Turn them on")).toHaveCount(0);

  const battery = mine.nth(0).getByRole("switch");
  await battery.click();
  await expect(battery).not.toBeChecked();
  await page.reload();
  await expect(battery).not.toBeChecked();
  await expect(mine.nth(1).getByRole("switch")).toBeChecked();
  // The choice also counts for later networks, so another run would start with it.
  await battery.click();
  await expect(battery).toBeChecked();

  // The rule editor holds the same alerts, and none of them sends.
  const { items } = (await (
    await request.get("/api/v1/alerts")
  ).json()) as Alerts;
  const quiet = items.find(
    (alert) =>
      alert.network_name === networkName && alert.name === "A radio goes quiet",
  );
  await page.goto(`/rules/${quiet?.id}/edit`);
  await expect(page.getByLabel("Rule name", { exact: true })).toHaveValue(
    "A radio goes quiet",
  );
  await expect(page.locator(".rule-editor")).not.toContainText("Airtime");
});

test("turns an alert off and on again from the keyboard", async ({ page }) => {
  const service = new RuleService();
  await service.install(page);
  await page.goto("/settings/alerts");
  await expect(page.getByRole("switch")).toHaveCount(3);
  const battery = alertSwitch(page, /^A battery runs low/);
  await expect(battery).toBeChecked();
  await expectAccessible(page);

  await battery.focus();
  await page.keyboard.press("Space");
  await expect(battery).not.toBeChecked();
  await expect(battery).toBeFocused();
  await page.keyboard.press("Space");
  await expect(battery).toBeChecked();
  expect(service.writes.map(({ call, body }) => [call, body])).toEqual([
    ["pause", { revision: 1 }],
    ["resume", { revision: 2 }],
  ]);
  expect(new Set(service.writes.map(({ key }) => key)).size).toBe(2);
});

test("keeps a switch as it was when the change fails, and shows why", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new RuleService();
  await service.install(page);
  await page.route("**/api/v1/rules/alert-quiet/pause", (route) =>
    problem(route, 409, "rule_changed", "The rule changed in another session."),
  );
  await page.goto("/settings/alerts");
  const quiet = alertSwitch(page, /^A radio goes quiet/);
  await expect(quiet).toBeChecked();
  await quiet.click();
  await expect(page.getByRole("status")).toContainText([
    "The rule changed in another session.",
  ]);
  await expect(quiet).toBeChecked();

  // A change from another session reaches the open page.
  service.alerts = {
    ...service.alerts,
    items: service.alerts.items.map((alert) => ({
      ...alert,
      status: "paused",
    })),
  };
  await refreshObservations(page);
  await expect(quiet).not.toBeChecked();
});

test("changes one switch at a time", async ({ page }) => {
  const service = new RuleService();
  await service.install(page);
  let finish = () => {};
  const held = new Promise<void>((resolve) => {
    finish = resolve;
  });
  await page.route("**/api/v1/rules/alert-battery/pause", async (route) => {
    await held;
    await route.fallback();
  });
  await page.goto("/settings/alerts");
  const battery = alertSwitch(page, /^A battery runs low/);
  const quiet = alertSwitch(page, /^A radio goes quiet/);
  await battery.click();
  await expect(battery).toHaveAttribute("aria-busy", "true");
  await expect(battery).toBeEnabled();
  await expect(quiet).toBeDisabled();
  finish();
  await expect(battery).not.toBeChecked();
  await quiet.click();
  await expect(quiet).not.toBeChecked();
  expect(service.writes.map(({ call }) => call)).toEqual(["pause", "pause"]);
});

test("shows the switches after a first read that failed", async ({ page }) => {
  await stopLiveUpdates(page);
  const service = new RuleService();
  await service.install(page);
  let works = false;
  await page.route("**/api/v1/alerts", (route) =>
    works
      ? route.fallback()
      : problem(route, 503, "unavailable", "The service is unavailable."),
  );
  await page.goto("/settings/alerts");
  await expect(page.locator("#main")).toContainText(
    "The service is unavailable.",
  );
  await expect(page.getByRole("switch")).toHaveCount(0);
  works = true;
  await button(page, "Try again to load alerts").click();
  await expect(page.getByRole("switch")).toHaveCount(3);
  await expect(page.locator("#main")).not.toContainText(
    "The service is unavailable.",
  );
});

for (const [path, recovered] of [
  ["/settings/alerts", "Fixture Ridge is silent"],
  ["/settings/alerts/new", "Add this alert"],
] as const) {
  test(`retries a failed attention read on ${path}`, async ({ page }) => {
    await stopLiveUpdates(page);
    const service = new RuleService();
    service.attention = [item()];
    await service.install(page);
    let works = false;
    await page.route("**/api/v1/attention", (route) =>
      works
        ? route.fallback()
        : problem(route, 503, "unavailable", "Notices could not be read."),
    );
    await page.goto(path);
    await expect(page.getByText("Notices could not be read.")).toBeVisible();
    works = true;
    await button(page, "Try again to load notices").click();
    await expect(page.getByText("Notices could not be read.")).toHaveCount(0);
    await expect(page.getByText(recovered, { exact: true })).toBeVisible();
  });
}

test("manages alerts without asking for attention when observation is unavailable", async ({
  page,
}) => {
  await withPermissions(page, ["rules:manage"]);
  const service = new RuleService();
  await service.install(page);
  let attentionReads = 0;
  await page.route("**/api/v1/attention", (route) => {
    attentionReads += 1;
    return problem(route, 403, "permission_denied", "Cannot read notices.");
  });
  await page.goto("/settings/alerts");
  await page.getByRole("link", { name: "Make your own", exact: true }).click();
  await button(page, "Add this alert").click();
  await expect(page.getByText("Alert added", { exact: true })).toBeVisible();
  expect(attentionReads).toBe(0);
});

test("says what an account without either permission needs for alerts", async ({
  page,
}) => {
  await withPermissions(page, ["messages:read"]);
  await page.goto("/settings");
  const row = page.locator('#main .link-row[href="/settings/alerts"]');
  await expect(row).toContainText("Radios that need a look");
  await expect(row).not.toContainText("Loading");
  await row.click();
  await expect(page.locator("#main")).toContainText(
    "This page needs an account that can see radios or change rules and alerts.",
  );
  await expect(button(page, "Check access again")).toBeVisible();
  await page.goto("/settings/alerts/new");
  await expect(button(page, "Check access again")).toHaveCount(1);
  await expect(page.locator("#main")).toContainText(
    "This page needs an account that can add alerts.",
  );
  await expect(button(page, "Add this alert")).toHaveCount(0);
});

for (const [answer, on, said] of [
  ["Turn them on", true, "Alerts are on"],
  ["Not now", false, "Alerts stay off"],
] as const)
  test(`offers the alerts once after an update: ${answer}`, async ({
    page,
  }) => {
    const service = new RuleService();
    service.alerts = {
      ...service.alerts,
      items: service.alerts.items.map((alert) => ({
        ...alert,
        status: "disabled",
      })),
      offer: true,
    };
    await service.install(page);
    await page.goto("/settings");
    await expect(
      page.locator('#main .link-row[href="/settings/alerts"]'),
    ).toContainText("Ready to turn on");
    await openSettings(page, "Alerts");
    const battery = alertSwitch(page, /^A battery runs low/);
    await expect(battery).not.toBeChecked();
    await expectAccessible(page);

    await button(page, answer).click();
    await expect(page.locator("#main")).toContainText(said);
    await expect(button(page, "Turn them on")).toHaveCount(0);
    await expect(heading(page)).toBeFocused();
    await expect(battery).toBeChecked({ checked: on });
    expect(service.writes).toMatchObject([
      { call: "answer offer", body: { accept: on } },
    ]);
    await backLink(page).click();
    await expect(
      page.locator('#main .link-row[href="/settings/alerts"]'),
    ).not.toContainText("Ready to turn on");
  });

test("shows what another session answered to the offer", async ({ page }) => {
  await stopLiveUpdates(page);
  const service = new RuleService();
  const answered = service.alerts;
  service.alerts = { ...answered, offer: true };
  await service.install(page);
  await page.route("**/api/v1/alerts/offer", (route) => {
    service.alerts = answered;
    return problem(
      route,
      409,
      "alerts_already_answered",
      "Someone already answered this.",
    );
  });
  await page.goto("/settings/alerts");
  await button(page, "Not now").click();
  await expect(page.locator("#main")).toContainText(
    "Someone already answered this.",
  );
  await expect(button(page, "Turn them on")).toHaveCount(0);
  await expect(alertSwitch(page, /^A battery runs low/)).toBeChecked();
});

test("offers nothing to an account that cannot change alerts", async ({
  page,
}) => {
  const service = new RuleService();
  service.alerts = { ...service.alerts, offer: true };
  await service.install(page);
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), permissions: ["observe:read"] },
    });
  });
  await page.goto("/settings");
  await expect(
    page.locator('#main .link-row[href="/settings/alerts"]'),
  ).toContainText("Nothing needs a look");
});

test("says in words that an entry is critical", async ({ page }) => {
  const service = new RuleService();
  service.attention = [item({ title: "Battery is low", severity: "critical" })];
  await service.install(page);
  await page.goto("/settings/alerts");
  await expect(
    page.getByRole("list", { name: "Needs a look" }).getByRole("listitem"),
  ).toContainText("Critical, ");
});

test("makes an alert from two choices", async ({ page }) => {
  const service = new RuleService();
  await service.install(page);
  await page.goto("/settings/alerts");
  await page.getByRole("link", { name: "Make your own", exact: true }).click();
  await expect(heading(page)).toHaveText("Tell me when");
  await expect(heading(page)).toBeFocused();
  await expect(page).toHaveTitle("Tell me when · BunnyUI");
  await expectAccessible(page);

  const radio = page.getByLabel("Which radio", { exact: true });
  const event = page.getByLabel("What you want to hear about", { exact: true });
  const events = (): Promise<string[]> =>
    event.locator("option").allTextContents();
  const usual = [
    "Sends a channel message",
    "Goes quiet for 6 hours",
    "Battery drops below 20%",
  ];
  expect(await events()).toEqual(usual);
  await radio.selectOption("any");
  expect(await events()).toEqual([...usual, "Is heard for the first time"]);
  await event.selectOption("first_heard");
  // Only a radio that nobody named can be heard for the first time.
  await radio.selectOption("mine");
  await expect(event).toHaveValue("message");
  await event.selectOption("quiet");
  await button(page, "Add this alert").click();

  await expect(page).toHaveURL(/\/settings\/alerts$/);
  await expect(heading(page)).toHaveText("Alerts");
  await expect(page.locator("#main")).toContainText("Alert added");
  await expect(page.getByRole("switch")).toHaveCount(4);
  expect(service.writes).toMatchObject([
    {
      call: "add alert",
      body: { radios: "mine", event: "quiet", node_id: null },
    },
  ]);
});

test("keeps the alerts usable with large text", async ({ page }) => {
  const service = new RuleService();
  service.attention = [item({ title: "Battery is low" })];
  await service.install(page);
  for (const path of ["/settings/alerts", "/settings/alerts/new"]) {
    await page.goto(path);
    await expect(heading(page)).toBeVisible();
    await expectLargeText(page);
  }
});

test("asks for the choices only when it knows them", async ({ page }) => {
  await stopLiveUpdates(page);
  const service = new RuleService();
  await service.install(page);
  let finish = () => {};
  const held = new Promise<void>((resolve) => {
    finish = resolve;
  });
  let works = false;
  await page.route("**/api/v1/alerts", async (route) => {
    await held;
    if (works) await route.fallback();
    else await problem(route, 503, "unavailable", "Choices could not be read.");
  });
  await page.goto("/settings/alerts/new");
  await expect(heading(page)).toHaveText("Tell me when");
  await expect(
    page.getByText("Loading alerts…", { exact: true }),
  ).toBeVisible();
  await expect(button(page, "Add this alert")).toHaveCount(0);
  finish();
  await expect(page.getByText("Choices could not be read.")).toBeVisible();
  works = true;
  await button(page, "Try again to load alerts").click();
  await expect(
    page.getByLabel("What you want to hear about", { exact: true }),
  ).toHaveValue("message");
});

test("stays on the page opened before an alert save answers", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  let finish = () => {};
  const held = new Promise<void>((resolve) => {
    finish = resolve;
  });
  await page.route("**/api/v1/alerts", async (route) => {
    if (route.request().method() === "POST") await held;
    await route.fallback();
  });
  await page.goto("/settings/alerts/new");
  const isSave = (request: { method(): string; url(): string }) =>
    request.method() === "POST" && request.url().endsWith("/api/v1/alerts");
  const sent = page.waitForRequest(isSave);
  const reply = page.waitForResponse((response) => isSave(response.request()));
  try {
    await button(page, "Add this alert").click();
    await sent;
    await openSettings(page, "Appearance");
  } finally {
    finish();
  }
  await (await reply).finished();
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
      }),
  );
  await expect(page).toHaveURL(/\/settings\/appearance$/);
  await expect(heading(page)).toHaveText("Appearance");
});

test("names one radio, and explains an alert that the service refuses", async ({
  page,
}) => {
  const service = new RuleService();
  await service.install(page);
  const sent: Array<{ body: unknown; key: string | undefined }> = [];
  await page.route("**/api/v1/alerts", (route) => {
    const request = route.request();
    if (request.method() !== "POST") return route.fallback();
    sent.push({
      body: request.postDataJSON(),
      key: request.headers()["idempotency-key"],
    });
    return problem(
      route,
      409,
      "alert_needs_connection",
      "Connect a radio first.",
    );
  });
  await page.goto("/settings/alerts/new");
  const { id, name } = await firstRadio(page);
  await page.getByLabel("Which radio", { exact: true }).selectOption("one");
  const radio = page.getByRole("combobox", { name: "Radio", exact: true });
  await radio.fill("no fictional radio");
  await button(page, "Add this alert").click();
  await expect(radio).toBeFocused();
  await expect(radio).toHaveAccessibleDescription(
    /Choose a radio from the list\./,
  );
  expect(sent).toEqual([]);
  await radio.fill(name);
  await button(page, "Add this alert").click();
  await expect(page.locator("#main")).toContainText("Connect a radio first.");
  await button(page, "Add this alert").click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[0]?.body).toEqual({
    radios: "one",
    event: "message",
    node_id: id,
  });
  // The same choice sent again must not add a second alert.
  expect(sent[1]).toEqual(sent[0]);
  await expect(page).toHaveURL(/\/settings\/alerts\/new$/);
});

test("offers the radios while a person types, and closes the list when they leave it", async ({
  page,
}) => {
  await page.goto("/settings/alerts/new");
  const { name } = await firstRadio(page);
  await page.getByLabel("Which radio", { exact: true }).selectOption("one");
  const radio = page.getByRole("combobox", { name: "Radio", exact: true });
  const list = page.getByRole("listbox", { name: "Suggestions" });
  const options = list.getByRole("option");
  await expect(list).toHaveCount(0);
  await radio.click();
  await expect(options).not.toHaveCount(0);
  await expect(radio).toHaveAttribute("aria-expanded", "true");
  await expectAccessible(page);

  // Escape closes the list only, and the page stays open.
  await page.keyboard.press("Escape");
  await expect(list).toHaveCount(0);
  await expect(radio).toBeFocused();
  await expect(heading(page)).toHaveText("Tell me when");
  await page.keyboard.press("ArrowDown");
  await expect(options.first()).toHaveAttribute("aria-selected", "true");
  await heading(page).click();
  await expect(list).toHaveCount(0);

  await radio.fill(name.slice(0, 4).toUpperCase());
  await options.filter({ hasText: name }).first().click();
  await expect(radio).toHaveValue(name);
  await expect(radio).toBeFocused();
  await expect(list).toHaveCount(0);
  await radio.fill("no fictional radio");
  await expect(list).toHaveCount(0);
  await expect(radio).toHaveAccessibleDescription(
    /Choose a radio from the list\./,
  );
});

async function firstRadio(page: Page): Promise<{ id: string; name: string }> {
  const radio = await page.evaluate(async () => {
    const response = await fetch("/api/v1/snapshot");
    const { nodes } = (await response.json()) as {
      nodes: Array<{ id: string; name: string }>;
    };
    return nodes[0];
  });
  if (!radio) throw new Error("The fixture has no radio.");
  return radio;
}

test("fits a phone, and leads from an alert to its radio", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const service = new RuleService();
  await service.install(page);
  await page.goto("/map");
  const radio = await firstRadio(page);
  service.attention = [
    item({ title: "Battery is low", node_id: radio.id, node_name: radio.name }),
  ];
  await page.goto("/settings/alerts");
  await expect(page.getByRole("listitem")).not.toHaveCount(0);
  await expectReflow(page);
  await expectAccessible(page);
  await button(page, `Open radio: ${radio.name}`).click();
  await expect(selectionHeading(page)).toHaveText(radio.name);
  await page.goto("/settings/alerts/new");
  await expectReflow(page);
});
