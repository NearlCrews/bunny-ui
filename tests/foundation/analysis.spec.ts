import { expect, type Page, type Route, test } from "@playwright/test";
import {
  exampleRun,
  unanswered,
} from "../../apps/web/src/features/analysis/fixtures";
import type {
  AnalysisResult,
  RunView,
  SettingsView,
  SourceCoverage,
  WeatherState,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import {
  AnalysisService,
  OTHER_THREAD,
  RIDGE,
  THREAD,
  WeatherPlaces,
} from "./analysis-mock";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectLargeText,
  expectSimple,
  expectTidy,
  tabTo,
  withPermissions,
} from "./page-checks";
import {
  leaving,
  own,
  pressCenter,
  radio,
  serve,
  serveOne,
} from "./radio-mesh";
import { problem } from "./rules-mock";
import {
  backLink,
  clearCenter,
  openAdvanced,
  openInspector,
  openPlace,
} from "./workspace-controls";

const signIn = renewedSignIn();
const NODE = "Fixture Ridge";
/** Requests that a page sent to any other host. A page never needs one. */
let foreign: string[] = [];

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  foreign = [];
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== fixtureMetadata.origin && url.protocol !== "blob:") {
      foreign.push(url.href);
      await route.abort();
    } else await route.continue();
  });
});
test.afterEach(async ({ page }) => {
  expect(foreign).toEqual([]);
  await page.unrouteAll({ behavior: "wait" });
});

const button = (page: Page, name: string | RegExp) =>
  page.getByRole("button", { name, exact: true });
const question = (page: Page) =>
  page.getByRole("textbox", {
    name: /^(Or ask your own question|Ask something else)$/,
  });
const send = (page: Page) => button(page, "Ask");
const askHeading = (page: Page) =>
  page.getByRole("heading", { level: 1, name: "Ask about your mesh" });
const scope = (page: Page) =>
  page.getByRole("region", { name: "Scope", exact: true });
const result = (page: Page) => page.getByRole("region", { name: "Result" });
const calculation = (page: Page, name: string) =>
  page.getByRole("radio", { name: new RegExp(`^${name}`) });
const period = (page: Page) => page.getByLabel("Period", { exact: true });
const answer = (page: Page) => page.locator(".answer-box");
const isBodyFocused = (page: Page) =>
  page.evaluate(() => document.activeElement === document.body);
/** A promise that a test settles, to hold one reply. */
function gate(): { opened: Promise<void>; open: () => void } {
  let open = (): void => {};
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  return { opened, open };
}
const openSection = (page: Page, name: string): Promise<void> =>
  page
    .locator(".advanced > summary")
    .getByText(name, { exact: true })
    .last()
    .click();
const FACTS = "The facts behind this answer";
const READS = "Advanced: what Ask reads and sends";
const capture = (page: Page, name: string, fullPage = true) =>
  captureReference(page, "analysis-reference", name, fullPage);

async function openNodes(page: Page): Promise<void> {
  await page.goto("/nodes");
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
}

type Link = Workspace["links"][number];

async function realLinks(page: Page): Promise<[Link, ...Link[]]> {
  const response = await page.request.get("/api/v1/workspace");
  const { links } = (await response.json()) as Workspace;
  const [first, ...rest] = links;
  if (!first) throw new Error("The fixture needs a link.");
  return [first, ...rest];
}

/** The authored answer, about a link that the fixture really has. */
const withLink = (run: RunView, link: Link): RunView =>
  JSON.parse(
    JSON.stringify(run)
      .replaceAll("fictional-ridge", link.transmitter)
      .replaceAll("fictional-valley", link.receiver)
      .replaceAll('"local_reception"', JSON.stringify(link.evidence)),
  ) as RunView;

async function ask(page: Page, text: string): Promise<void> {
  await question(page).fill(text);
  await send(page).click();
}

test("explains a selected node, and names never leave", async ({ page }) => {
  test.setTimeout(90_000);
  await openNodes(page);
  await page
    .locator(".radio-rows")
    .getByRole("button", { name: new RegExp(NODE) })
    .click();
  await openInspector(page);
  await button(page, "Ask AI about this").click();
  await expect(askHeading(page)).toBeFocused();
  await expect(page.locator(".conversation")).toContainText(`About ${NODE}`);
  await capture(page, "panel-new", false);
  await openSection(page, READS);
  await expect(scope(page)).toContainText(NODE);

  // The person can read exactly what would leave, and no name is in it.
  await question(page).fill(`Is ${NODE} heard less than before?`);
  await button(page, "Show what would be sent").click();
  await expect(
    page.getByRole("heading", { name: "Data to send" }),
  ).toBeFocused();
  const sent = page.getByRole("region", { name: "First request, exact text" });
  await expect(sent).toContainText("Node-");
  await expect(sent).not.toContainText(NODE);
  await expect(page.locator(".preview-data")).toContainText(
    "This demonstration answers with a script. Nothing leaves BunnyUI.",
  );
  await expect(page.locator(".conversation")).not.toContainText(
    "Claude Sonnet",
  );
  await capture(page, "panel-preview", false);
  await expectAccessible(page);

  await send(page).click();
  await expect(page.getByText(/^Radios heard in this period/)).toBeVisible({
    timeout: 40_000,
  });
  await expect(question(page)).toHaveValue("");
  const citation = page
    .locator(".answer-box")
    .getByRole("button", { name: /open fact/ })
    .first();
  await citation.focus();
  await page.keyboard.press("Enter");
  const cited = page.locator(".evidence-item:focus");
  await expect(cited).toBeVisible();
  await cited.getByRole("button", { name: "Back to the answer" }).click();
  await expect(citation).toBeFocused();
  await capture(page, "panel-answer", false);
  await expectAccessible(page);

  // The thread has its own address, continues there, and can be deleted.
  await expect(page).toHaveURL(/\/analysis\/[0-9a-f-]+$/);
  await expect(
    page.getByText(/^The next question uses the same records/),
  ).toBeVisible();
  await capture(page, "page-answer");
  await expectAccessible(page);
  await ask(page, "What should I check next?");
  await expect(page.getByText(/^Radios heard in this period/)).toHaveCount(2, {
    timeout: 40_000,
  });
  await button(page, "Delete thread").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete thread" })
    .click();
  await expect(page).toHaveURL("/analysis");
  await expect(page.getByText("Question thread deleted.")).toBeVisible();
});

test("opens a suggested rule as an unsaved draft", async ({ page }) => {
  let saved = 0;
  page.on("request", (request) => {
    if (
      request.method() !== "GET" &&
      /\/api\/v1\/rules(\/|$)/.test(new URL(request.url()).pathname) &&
      !request.url().includes("check")
    )
      saved += 1;
  });
  await page.goto("/analysis");
  await ask(page, "Alert me when a node goes silent.");
  await expect(answer(page)).toBeVisible({ timeout: 40_000 });
  await openSection(page, FACTS);
  await button(page, "Draft a rule").click();
  await expect(page).toHaveURL(/\/rules/);
  await expect(
    page.getByRole("textbox", { name: "Rule name", exact: true }),
  ).not.toHaveValue("");
  await capture(page, "rule-draft");
  await expectAccessible(page);
  expect(saved).toBe(0);
});

test("selects the link of a fact in the workspace", async ({ page }) => {
  const [link] = await realLinks(page);
  const service = new AnalysisService();
  await service.install(page);
  service.states = [withLink(exampleRun, link)];
  await openNodes(page);
  await openPlace(page, "Ask");
  await ask(page, "What changed?");
  await page.locator(".citation").first().click();
  await page
    .getByRole("button", { name: /^Show on the map: Change of the median SNR/ })
    .last()
    .click();
  await expect(page).toHaveURL(/\/map\?/);
  await expect(page.getByTestId("mesh-selection")).toContainText(" hears ");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  await capture(page, "panel-reveal", false);
  await expectAccessible(page);
});

test("calculates facts without a model", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/analysis/facts");
  for (const name of [
    "Comparison",
    "Summary",
    "Changes",
    "Patterns",
    "Weather",
  ]) {
    await calculation(page, name).check();
    await button(page, "Calculate").click();
    await expect(
      result(page).getByRole("heading", { name, exact: true, level: 2 }),
    ).toBeFocused();
    await capture(page, `facts-${name.toLowerCase()}`);
  }
  await expectAccessible(page);
});

test("opens the history of a link from a comparison", async ({ page }) => {
  const [link] = await realLinks(page);
  const run = withLink(exampleRun, link);
  const [snr, count, rain] = run.evidence.flatMap((item) => item.series ?? []);
  if (!snr || !count || !rain) throw new Error("The example needs series.");
  // Two radios received the link, and one hour of the rain is not known.
  const series = [
    { ...snr, subject: { ...snr.subject, setup: 1 } },
    {
      ...snr,
      id: "snr-2",
      subject: { ...snr.subject, setup: 2 },
      points: snr.points.map((point) => ({
        ...point,
        value: point.value === null ? null : point.value - 4,
      })),
    },
    count,
    {
      ...rain,
      points: rain.points.map((point, hour) =>
        hour === 16 ? { ...point, value: null } : point,
      ),
    },
  ];
  // The fixture is too small for a change of a link, so its facts are authored.
  await page.route(/\/analysis\/(comparison|links)\?/, async (route) => {
    const response = await route.fetch();
    const json = (await response.json()) as AnalysisResult;
    await route.fulfill({
      response,
      json: {
        ...json,
        facts: run.evidence.flatMap((item) => item.fact ?? []),
        events: run.evidence.flatMap((item) => item.event ?? []),
        series: route.request().url().includes("/links?") ? series : [],
      },
    });
  });
  await page.goto("/analysis/facts");
  await button(page, "Calculate").click();
  await result(page)
    .getByRole("button", { name: /^Link history/ })
    .first()
    .click();
  await expect(
    result(page).getByRole("heading", { name: "One link" }),
  ).toBeFocused();
  await expect(result(page).getByTestId("series-chart")).toBeVisible();
  await expect(
    result(page).getByRole("img", {
      name: /^Median SNR.*\(radio setup 1\).*Known values from 1 dB to 8 dB\./,
    }),
  ).toBeVisible();
  await expect(
    result(page).getByRole("img", {
      name: /^Median SNR.*\(radio setup 2\).*Known values from -3 dB to 4 dB\./,
    }),
  ).toBeVisible();
  await expect(result(page).locator(".series-unknown")).toHaveCount(1);
  await expect(scope(page)).toContainText("→");
  await expect(
    result(page).locator("summary", { hasText: "How this was" }).first(),
  ).toHaveAccessibleName(/^How this was calculated: /);
  await capture(page, "facts-link");
  await expectAccessible(page);

  await expect(
    result(page).getByRole("heading", { name: "Mesh", exact: true, level: 3 }),
  ).toBeVisible();
  await expect(page.locator(".facts-form")).toContainText(
    "Both directions between two radios. First choose the link on the map",
  );

  // Another calculation covers more than the link that the scope still names.
  const note = "This calculation does not use the link.";
  await calculation(page, "Summary").check();
  await expect(page.locator(".facts-form")).toContainText(note);
  await expect(result(page)).not.toContainText(note);
  await button(page, "Calculate").click();
  await expect(
    result(page).getByRole("heading", { name: "Summary" }),
  ).toBeFocused();
  await expect(result(page)).toContainText(note);
  await scope(page)
    .getByRole("button", { name: "Ask about every radio" })
    .focus();
  await page.keyboard.press("Enter");
  await expect(period(page)).toBeFocused();
  await expect(page.locator(".facts-form")).not.toContainText(note);
});

test("shows how long the sources collected in both compared periods", async ({
  page,
}) => {
  const coverage = (known: number): SourceCoverage[] => [
    {
      source_id: "fixture-mqtt",
      connected_seconds: known,
      limited_seconds: 0,
      gap_seconds: 0,
      unknown_seconds: 86_400 - known,
      dropped: 0,
    },
  ];
  await page.route(/\/analysis\/comparison\?/, async (route) => {
    const response = await route.fetch();
    const json = (await response.json()) as AnalysisResult;
    await route.fulfill({
      response,
      json: {
        ...json,
        coverage: coverage(86_400),
        baseline_coverage: coverage(0),
      },
    });
  });
  await page.goto("/analysis/facts");
  await button(page, "Calculate").click();
  const parts = result(page).getByRole("region", {
    name: /^Collection of each connection, /,
  });
  await expect(parts).toHaveCount(2);
  await expect(parts.first()).toContainText("100%");
  await expect(parts.last()).toContainText("Unknown");
  await expect(parts.last()).toContainText("state unknown for 24 hours");
});

test("continues at the first new fact after the last page of facts", async ({
  page,
}) => {
  await page.route(/\/analysis\/comparison\?/, async (route) => {
    const response = await route.fetch();
    const json = (await response.json()) as AnalysisResult;
    const example = exampleRun.evidence[1]?.fact;
    if (!example) throw new Error("The example needs a fact.");
    const facts = Array.from({ length: 40 }, (_, index) => ({
      ...example,
      id: `fact-${index}`,
      subject: { source_id: `source-${index}` },
    }));
    await route.fulfill({ response, json: { ...json, facts } });
  });
  await page.goto("/analysis/facts");
  await button(page, "Calculate").click();
  await button(page, "Show more facts").focus();
  await page.keyboard.press("Enter");
  await expect(button(page, "Show more facts")).toHaveCount(0);
  await expect(page.locator(".analysis-rows > li:focus")).toContainText(
    "source-30",
  );
});

test("says which period a pattern needs before it is calculated", async ({
  page,
}) => {
  await page.goto("/analysis/facts");
  await calculation(page, "Patterns").check();
  const notice = page.getByText("Choose a longer period");
  await expect(notice).toBeVisible();
  await period(page).selectOption({ label: "Last 7 days" });
  await expect(notice).toHaveCount(0);
  await page.getByRole("radio", { name: "Week", exact: true }).check();
  await expect(notice).toBeVisible();
  await expect(page.locator(".facts-form")).toContainText(
    "A weekly pattern needs the same hour in at least four weeks.",
  );
  await period(page).selectOption({ label: "Last 30 days" });
  await expect(notice).toHaveCount(0);
});

test("opens question and weather settings with only admin permission", async ({
  page,
}) => {
  await withPermissions(page, ["admin"]);
  await page.goto("/settings/analysis");
  await expect(
    page.getByRole("heading", { name: "Questions", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Weather", exact: true }),
  ).toBeVisible();
  await page.goto("/settings/analysis/new-place");
  await expect(page.locator("#page-heading")).toHaveText("Add a place");
  await way(page, "A town or city").check();
  await expect(
    page
      .getByRole("form", { name: "Look up a town" })
      .getByText("A demonstration. Nothing leaves BunnyUI.", { exact: true }),
  ).toBeVisible();
});

test("works without a model and without another host", async ({ page }) => {
  test.setTimeout(180_000);
  const asked: string[] = [];
  page.on("request", (request) => {
    if (/\/analysis\/(preview|runs)/.test(request.url()))
      asked.push(request.url());
  });
  // The replay answers with a script, so only this state of the provider is authored.
  await page.route("**/api/v1/analysis/availability", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), blocked: "provider_not_configured" },
    });
  });

  await page.goto("/settings/analysis");
  await expect(page.locator("#openrouter-key")).toBeVisible();
  // Without a place there is no weather to get.
  await expect(weatherSwitch(page)).toHaveCount(0);
  await page.getByRole("link", { name: "Add a place", exact: true }).click();
  await expect(page.locator("#page-heading")).toHaveText("Add a place");
  await expect(page.locator("#openrouter-key")).toBeHidden();
  await expect(page.locator("#page-heading")).toBeFocused();
  // The replay finds towns of its own, and contacts nobody.
  await way(page, "A town or city").check();
  await expect(page.locator("#main")).toContainText(
    "A demonstration. Nothing leaves BunnyUI.",
  );
  await page.getByLabel("Town or city", { exact: true }).fill("Nowhere");
  await button(page, "Look it up").click();
  await expect(page.locator("#main")).toContainText("No town found.");
  await page.getByLabel("Town or city", { exact: true }).fill("Harbor");
  await button(page, "Look it up").click();
  await expect(way(page, /^Fixture Harbor, Fictional/)).toHaveCount(2);
  await way(page, "Coordinates").check();
  await page.getByLabel("Name", { exact: true }).fill("Fictional base");
  await page.getByLabel("Latitude").fill("45.1");
  await page.getByLabel("Longitude").fill("11.1");
  await button(page, "Add place").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Place added: Fictional base.")).toBeVisible();
  await expect(page.locator("#page-heading")).toHaveText("AI and weather");
  await expect(page.locator("#page-heading")).toBeFocused();
  // A new place does not turn the weather on.
  const toggle = weatherSwitch(page);
  await expect(toggle).not.toBeChecked();
  await toggle.focus();
  await page.keyboard.press("Space");
  await expect(page.getByText("Weather is on.", { exact: true })).toBeVisible();
  await expect(toggle).toBeChecked();
  await expect(toggle).toBeFocused();
  await expect
    .poll(
      async () => {
        const response = await page.request.get("/api/v1/weather");
        const { sites } = (await response.json()) as WeatherState;
        return Boolean(sites[0]?.forecast_until);
      },
      { timeout: 90_000 },
    )
    .toBe(true);

  // A link of the workspace, and then every calculation, with real values of the replay.
  const [link] = await realLinks(page);
  await openNodes(page);
  await page.goto(
    `/map?selected_kind=link&selected=${encodeURIComponent(link.id)}`,
  );
  await openInspector(page);
  await button(page, "Ask AI about this").click();
  await expect(page.locator("#main")).toContainText(
    "No AI provider is set up yet.",
  );
  // Without a provider there is nothing to type a question for.
  await expect(send(page)).toHaveCount(0);
  await openSection(page, READS);
  await page.getByRole("link", { name: /^Calculated facts/ }).click();
  await expect(scope(page)).toContainText("→");
  const facts = result(page).getByRole("region", { name: /^Facts/ });
  const calculate = async (name: string): Promise<void> => {
    await calculation(page, name).check();
    await button(page, "Calculate").click();
    await expect(
      result(page).getByRole("heading", { name, exact: true, level: 2 }),
    ).toBeFocused();
  };
  await calculate("One link");
  await expect(facts).toContainText("Distinct observations of the link");
  await facts.getByText("How this was calculated").first().click();
  await expect(facts).toContainText(
    "Distinct observations of this link in this direction.",
  );
  await calculate("Weather");
  await expect(facts).toContainText("Median air temperature");
  await expect(result(page).getByTestId("series-chart").first()).toBeVisible();
  await expect(result(page)).toContainText(
    "Fictional weather for the authored replay.",
  );
  await expect(result(page)).not.toContainText("Open-Meteo.com");
  await expect(page.getByRole("link", { name: "CC BY 4.0" })).toHaveCount(0);
  await expectAccessible(page);
  await scope(page)
    .getByRole("button", { name: "Ask about every radio" })
    .click();
  await calculate("Summary");
  await expect(facts).toContainText("Radios heard");
  await calculate("Comparison");
  await expect(facts).toContainText("Before: ");
  await calculate("Changes");
  await expect(result(page).getByRole("region")).not.toHaveCount(0);
  await calculate("Patterns");
  await expect(result(page)).toContainText("Method version");

  await page.goto("/settings/analysis");
  await weatherSwitch(page).click();
  await expect(page.getByText("Weather is off.")).toBeVisible();
  await expect(weatherSwitch(page)).not.toBeChecked();
  await button(page, "Delete Fictional base").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete place" })
    .click();
  await expect(page.getByRole("list", { name: "Places" })).toHaveCount(0);
  expect(asked).toEqual([]);
  expect(foreign).toEqual([]);
});

test("asks before a press on the map discards a limit that was not saved", async ({
  page,
}) => {
  const places = new WeatherPlaces();
  places.added.push({ name: "Harbor", latitude: 42.2, longitude: -83.3 });
  await places.install(page);
  await serveOne(page);
  await page.goto("/settings/analysis");
  await openAdvanced(page);
  const limit = page.getByLabel("For one question, in USD");
  await limit.fill("9");
  await button(page, "Save model and limits").click();
  await expect(limit).toHaveAttribute("aria-invalid", "true");
  // Another change is stored. The refused limit was never sent.
  await weatherSwitch(page).click();
  await expect(page.getByText("Weather is on.", { exact: true })).toBeVisible();
  await pressCenter(page);
  const barn = await clearCenter(page);
  await button(page, "Cancel").click();
  await expect(limit).toHaveValue("9");
  // It is also not saved while the person adds a place.
  await page.getByRole("link", { name: "Add a place", exact: true }).click();
  await expect(page.locator("#page-heading")).toHaveText("Add a place");
  // The panel is narrower here. The radio stands where it stood.
  await page.locator(".renderer-canvas").click({ position: barn });
  await expect(leaving(page)).toBeVisible();
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
});

test("rounds a place exactly as the service does", async ({ page }) => {
  await page.goto("/settings/analysis");
  await page.getByRole("link", { name: "Add a place", exact: true }).click();
  await way(page, "Coordinates").check();
  for (const [index, exact] of [-123.75, -123.25, 123.25, 47.65].entries()) {
    await page.getByLabel("Latitude").fill("10");
    await page.getByLabel("Longitude").fill(String(exact));
    const text = await page
      .getByText(/^BunnyUI stores and sends only/)
      .textContent();
    const response = await page.request.post("/api/v1/weather/sites", {
      headers: {
        Origin: fixtureMetadata.origin,
        "Idempotency-Key": crypto.randomUUID(),
      },
      data: { name: `Rounded ${index}`, latitude: 10, longitude: exact },
    });
    expect(response.ok()).toBe(true);
    const { sites } = (await response.json()) as WeatherState;
    const site = sites.find((item) => item.site.name === `Rounded ${index}`);
    expect(text).toContain(`10.0, ${site?.site.place.longitude.toFixed(1)}.`);
    const removed = await page.request.delete(
      `/api/v1/weather/sites/${site?.site.id}`,
      {
        headers: {
          Origin: fixtureMetadata.origin,
          "Idempotency-Key": crypto.randomUUID(),
        },
      },
    );
    expect(removed.status()).toBe(200);
  }
});

test("keeps the keyboard in place while a place changes", async ({ page }) => {
  const id = "fictional-site";
  let name = "Fictional ridge";
  await page.route(/\/api\/v1\/weather/, async (route) => {
    const request = route.request();
    if (request.method() === "PUT" && request.url().endsWith(id))
      name = (request.postDataJSON() as { name: string }).name;
    const state: WeatherState = {
      settings: { revision: 1, enabled: true },
      fixture_mode: false,
      paused: null,
      sites: [
        {
          site: {
            id,
            name,
            place: { latitude: 10.1, longitude: 20.6 },
            revision: 1,
            created_at: "2026-12-01T00:00:00Z",
          },
          forecast_until: null,
          reanalysis_since: "2026-11-01T00:00:00Z",
          reanalysis_until: "2026-12-01T00:00:00Z",
        },
      ],
    };
    await route.fulfill({ json: state });
  });
  await page.goto("/settings/analysis");
  await expect(page.getByRole("list", { name: "Places" })).toContainText(
    "Near 10.1, 20.6. No forecast yet.",
  );
  await openAdvanced(page);
  // Two batches with a gap between them look the same here.
  await expect(page.locator("#main details.advanced")).toContainText(
    "Weather history between 2026-10-31 20:00:00 EDT and 2026-11-30 19:00:00 EST, which can have gaps.",
  );
  const rename = button(page, /^Rename /);
  const field = page.getByLabel("New name");
  await rename.focus();
  await page.keyboard.press("Enter");
  await expect(field).toBeFocused();
  await tabTo(button(page, "Cancel"));
  await page.keyboard.press("Enter");
  await expect(rename).toBeFocused();
  await page.keyboard.press("Enter");
  await field.fill("");
  await button(page, "Save name").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Enter a name for this place.")).toBeVisible();
  await expect(field).toBeFocused();
  await field.fill("Fictional summit");
  await page.keyboard.press("Enter");
  await expect(button(page, "Rename Fictional summit")).toBeFocused();
});

/** One way to say where a place is, or one town of a lookup. */
const way = (page: Page, name: string | RegExp) =>
  page.getByRole("radio", { name, exact: true });

/** Open the page with fictional radios and places. */
async function openNewPlace(
  page: Page,
  nodes: Workspace["nodes"],
): Promise<WeatherPlaces> {
  const places = new WeatherPlaces();
  await places.install(page);
  await serve(page, { nodes });
  await page.goto("/settings/analysis/new-place");
  await expect(way(page, "A town or city")).toBeVisible();
  return places;
}

test("adds the place of the own radio, and asks nobody for it", async ({
  page,
}) => {
  const places = await openNewPlace(page, [
    radio("other", "Fictional neighbor", [-84, 43]),
    radio("own", "Attic", [-83.0421, 42], { own_source_id: "src-1" }),
    radio("lost", "Fictional shed", null, { own_source_id: "src-2" }),
  ]);
  await expect(way(page, /^Where my radio is/)).toHaveCount(1);
  await expect(way(page, "Where my radio is: Attic")).toBeChecked();
  const name = page.getByLabel("Name", { exact: true });
  await expect(name).toHaveValue("Attic");
  await expect(page.locator("#main")).toContainText(
    "BunnyUI stores and sends only 42.0, -83.0.",
  );
  await capture(page, "place-radio");
  await expectSimple(page);
  await expectTidy(page);
  await expectAccessible(page);
  await tabTo(button(page, "Add place"));
  await page.keyboard.press("Enter");
  await expect(page.getByText("Place added: Attic.")).toBeVisible();
  await expect(page.locator("#page-heading")).toHaveText("AI and weather");
  await expect(page.locator("#page-heading")).toBeFocused();
  expect(places.added).toEqual([
    { name: "Attic", latitude: 42, longitude: -83 },
  ]);
  expect(places.lookups).toEqual([]);

  // Another place needs another name.
  await page.getByRole("link", { name: "Add a place", exact: true }).click();
  await expect(name).toHaveValue("Attic 2");
});

test("offers each own radio that has a place", async ({ page }) => {
  const places = await openNewPlace(page, [
    // Its connection is gone, so it comes after the connected one.
    radio("cabin", "A cabin", [11.1, 45.1], { own_source_id: "gone" }),
    own,
  ]);
  const group = page.getByRole("group", { name: "Where is it?" });
  await expect(group.locator("label")).toHaveText([
    "Where my radio is: Attic",
    "Where my radio is: A cabin",
    "A town or city",
    "Coordinates",
  ]);
  await tabTo(way(page, "Where my radio is: Attic"));
  await page.keyboard.press("ArrowDown");
  await expect(way(page, "Where my radio is: A cabin")).toBeChecked();
  await expect(way(page, "Where my radio is: A cabin")).toBeFocused();
  const name = page.getByLabel("Name", { exact: true });
  await expect(name).toHaveValue("A cabin");
  // A typed name stays when the person chooses another radio.
  await name.fill("My hill");
  await way(page, "Where my radio is: Attic").check();
  await expect(name).toHaveValue("My hill");
  await button(page, "Add place").click();
  await expect(page.getByText("Place added: My hill.")).toBeVisible();
  expect(places.added).toEqual([
    { name: "My hill", latitude: 42, longitude: -83 },
  ]);
});

test("finds a town with the keyboard, only when the person asks", async ({
  page,
}) => {
  const places = await openNewPlace(page, [
    radio("other", "Fictional neighbor", [-84, 43]),
  ]);
  // Without an own radio that has a place, the town comes first.
  await expect(way(page, "A town or city")).toBeChecked();
  await expect(page.locator("#main")).toContainText(
    "What you type goes to Open-Meteo.",
  );
  await expect(button(page, "Add place")).toHaveCount(0);
  await expectSimple(page);
  const field = page.getByLabel("Town or city", { exact: true });
  await tabTo(button(page, "Look it up"));
  await page.keyboard.press("Enter");
  await expect(page.locator("#place-town-error")).toHaveText(
    "Enter the name of a town.",
  );
  await expect(field).toBeFocused();
  await page.keyboard.type("Berlin");
  expect(places.lookups).toEqual([]);
  await page.keyboard.press("Enter");
  await expect(page.getByText("2 towns found.")).toBeVisible();
  await expect(field).toBeFocused();
  expect(places.lookups.map(({ words }) => words)).toEqual(["Berlin"]);
  // An address can end in a log, so the words are not in it.
  expect(places.lookups[0]?.url).not.toContain("Berlin");
  await expect(button(page, "Add place")).toHaveCount(0);

  const first = way(page, "Berlin, State of Berlin, Germany");
  const second = way(page, "Berlin, New Hampshire, United States");
  await expect(first).not.toBeChecked();
  await tabTo(first);
  await page.keyboard.press("ArrowDown");
  await expect(second).toBeChecked();
  await expect(second).toBeFocused();
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Berlin");
  await expect(page.locator("#main")).toContainText(
    "BunnyUI stores and sends only 44.5, -71.2.",
  );
  await capture(page, "place-town");
  await expectSimple(page);
  await expectTidy(page);
  await expectAccessible(page);

  // Another way and back keeps what was found.
  await way(page, "Coordinates").check();
  await expect(field).toBeHidden();
  await way(page, "A town or city").check();
  await expect(field).toHaveValue("Berlin");
  await expect(second).toBeChecked();
  await tabTo(button(page, "Add place"));
  await page.keyboard.press("Enter");
  await expect(page.getByText("Place added: Berlin.")).toBeVisible();
  await expect(page.locator("#page-heading")).toBeFocused();
  expect(places.added).toEqual([
    { name: "Berlin", latitude: 44.5, longitude: -71.2 },
  ]);
  expect(places.lookups).toHaveLength(1);
});

test("says what to do when a lookup finds nothing or fails", async ({
  page,
}) => {
  const places = await openNewPlace(page, []);
  const failed =
    "Open-Meteo could not be reached. Check the internet connection and try again, or enter coordinates.";
  places.answers = [
    (route) => route.fulfill({ json: { towns: [] } }),
    (route) => problem(route, 503, "town_lookup_unreachable", failed),
  ];
  const field = page.getByLabel("Town or city", { exact: true });
  const find = button(page, "Look it up");
  await field.fill("Berlin, Japan");
  await find.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#place-town-error")).toHaveText(
    "No town found. Check the spelling, or leave out the country.",
  );
  await expect(
    page.getByRole("status").getByText("No town found."),
  ).toHaveCount(1);
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("Berlin, Japan");
  await expectAccessible(page);

  await field.fill("Berlin");
  await find.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").getByText(failed)).toBeVisible();
  await expect(page.locator("#place-town-error")).toHaveCount(0);
  await expect(find).toBeFocused();
  await expect(field).toHaveValue("Berlin");
  await expect(button(page, "Add place")).toHaveCount(0);
  await expectAccessible(page);

  await page.keyboard.press("Enter");
  await expect(page.getByText("2 towns found.")).toBeVisible();
  await expect(page.getByText(failed)).toHaveCount(0);
  await expect(find).toBeFocused();
  await way(page, /^Berlin, State/).check();
  await expectLargeText(page);
});

test("still adds a place when the own radios cannot be read", async ({
  page,
}) => {
  const places = new WeatherPlaces();
  await places.install(page);
  await page.route(/\/api\/v1\/workspace(\?|$)/, (route) =>
    problem(route, 503, "unavailable", "The service is not ready."),
  );
  await page.goto("/settings/analysis/new-place");
  await expect(page.locator("#main")).toContainText(
    "BunnyUI cannot read where your radio is.",
  );
  await expect(way(page, "A town or city")).toBeChecked();
  await way(page, "Coordinates").check();
  await page.getByLabel("Latitude").fill("10.1234");
  await page.getByLabel("Longitude").fill("20.5678");
  await page.getByLabel("Name", { exact: true }).fill("Fictional reef");
  await button(page, "Add place").click();
  await expect(page.getByText("Place added: Fictional reef.")).toBeVisible();
  expect(places.added).toEqual([
    { name: "Fictional reef", latitude: 10.1, longitude: 20.6 },
  ]);
});

const weatherSwitch = (page: Page) =>
  page.getByRole("switch", { name: "Get the weather" });

/** The settings of a key that the connector has not checked yet. */
async function uncheckedKey(page: Page): Promise<SettingsView> {
  const response = await page.request.get("/api/v1/analysis/provider");
  const view = (await response.json()) as SettingsView;
  return {
    ...view,
    fixture_mode: false,
    settings: {
      ...view.settings,
      revision: 1,
      key: { ...view.settings.key, state: "unchecked" },
    },
  };
}

test("does not replace saved settings with an older read", async ({ page }) => {
  const old = await uncheckedKey(page);
  const { opened, open } = gate();
  let reads = 0;
  await page.route("**/api/v1/analysis/provider", async (route) => {
    if (route.request().method() === "PUT")
      return route.fulfill({
        json: {
          ...old,
          settings: {
            ...old.settings,
            revision: 2,
            budgets: { ...old.settings.budgets, run: 700_000 },
          },
        },
      });
    reads += 1;
    if (reads === 2) await opened;
    // The canceled read has no page to answer.
    return route.fulfill({ json: old }).catch(() => {});
  });
  await page.goto("/settings/analysis");
  const limit = page.getByLabel("For one question, in USD");
  await openAdvanced(page);
  await expect(limit).toBeVisible();
  await expect.poll(() => reads).toBe(2);
  await limit.fill("0.70");
  await button(page, "Save model and limits").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Model and limits saved.")).toBeVisible();
  await expect(button(page, "Save model and limits")).toBeFocused();
  open();
  await page.waitForTimeout(500);
  await expect(limit).toHaveValue("0.70");
});

test("stores a key, and answers no question before a person allows it", async ({
  page,
}) => {
  const response = await page.request.get("/api/v1/analysis/provider");
  const view = (await response.json()) as SettingsView;
  let state: SettingsView = { ...view, fixture_mode: false };
  const change = (settings: Partial<SettingsView["settings"]>): void => {
    state = {
      ...state,
      settings: {
        ...state.settings,
        ...settings,
        revision: (state.settings.revision ?? 0) + 1,
      },
    };
  };
  const key = (name: "missing" | "usable") => ({
    ...view.settings.key,
    state: name,
  });
  state.settings = { ...state.settings, enabled: false, key: key("missing") };
  const keys: unknown[] = [];
  const saved: Array<Record<string, unknown>> = [];
  await page.route(/\/api\/v1\/analysis\/provider/, (route) => {
    const request = route.request();
    if (request.url().includes("/provider/key")) {
      if (request.method() !== "DELETE") keys.push(request.postDataJSON());
      change({
        enabled: false,
        key: key(request.method() === "DELETE" ? "missing" : "usable"),
      });
    } else if (request.method() === "PUT") {
      const body = request.postDataJSON();
      saved.push(body);
      change({ enabled: body.enabled });
    }
    return route.fulfill({ json: state });
  });
  await page.goto("/settings/analysis");
  const answers = page.getByRole("switch", { name: /^Answer questions/ });
  await expect(answers).toHaveCount(0);
  await capture(page, "no-key");
  const field = page.locator("#openrouter-key");
  await field.fill("fictional-key");
  await button(page, "Save key").click();
  await expect(field).toBeFocused();
  await expect(field).toHaveAccessibleDescription(/It starts with sk-or-v1-/);
  await field.fill("sk-or-v1-fictional-key");
  await button(page, "Save key").click();
  await expect(answers).not.toBeChecked();
  expect(keys).toMatchObject([{ key: "sk-or-v1-fictional-key" }]);
  await expect(page.locator("body")).not.toContainText("fictional-key");
  await answers.click();
  await expect(page.getByText("Questions are on.")).toBeVisible();
  await expect(answers).toBeChecked();
  expect(saved).toMatchObject([{ enabled: true }]);
  await capture(page, "key");
  await expectAccessible(page);

  await openAdvanced(page);
  await button(page, "Delete key").click();
  await page
    .getByRole("dialog", { name: "Delete the OpenRouter key?" })
    .getByRole("button", { name: "Delete key", exact: true })
    .click();
  await expect(answers).toHaveCount(0);
  await expect(field).toBeVisible();
});

test("stops asking for the state of a key that nobody checks", async ({
  page,
}) => {
  const old = await uncheckedKey(page);
  let reads = 0;
  await page.route("**/api/v1/analysis/provider", (route) => {
    reads += 1;
    return route.fulfill({ json: old });
  });
  await page.clock.install();
  await page.goto("/settings/analysis");
  const paused = page.getByText("The key is still not checked");
  for (let step = 0; step < 60 && !(await paused.isVisible()); step += 1) {
    await page.clock.runFor(3000);
    await page.waitForTimeout(50);
  }
  await expect(paused).toBeVisible();
  expect(reads).toBe(21);
  await page.clock.runFor(30_000);
  expect(reads).toBe(21);
  await button(page, "Try again").focus();
  await page.keyboard.press("Enter");
  await expect(paused).toHaveCount(0);
  await expect(page.locator("#page-heading")).toBeFocused();
});

test("keeps the settings of analysis and weather", async ({ page }) => {
  await page.goto("/settings/analysis");
  await openAdvanced(page);
  const limit = page.getByLabel("For one question, in USD");
  await limit.fill("9");
  await button(page, "Save model and limits").click();
  await expect(limit).toBeFocused();
  await expect(limit).toHaveAttribute("aria-invalid", "true");
  await limit.fill("0.50");
  await button(page, "Save model and limits").click();
  await expect(page.getByText("Model and limits saved.")).toBeVisible();
  await page.reload();
  await openAdvanced(page);
  await expect(limit).toHaveValue("0.50");

  // The exact place never leaves the page.
  const body = page.waitForRequest(
    (request) => request.method() === "POST" && /sites$/.test(request.url()),
  );
  await page.getByRole("link", { name: "Add a place", exact: true }).click();
  await way(page, "Coordinates").check();
  await button(page, "Add place").click();
  await expect(page.getByText("Enter a name for this place.")).toBeVisible();
  await expect(page.getByLabel("Latitude")).toBeFocused();
  await page.getByLabel("Name", { exact: true }).fill("Fictional ridge");
  await page.getByLabel("Latitude").fill("10.1234");
  await page.getByLabel("Longitude").fill("20.5678");
  await expect(
    page.getByText("BunnyUI stores and sends only 10.1, 20.6."),
  ).toBeVisible();
  await capture(page, "place");
  await expectAccessible(page);
  await button(page, "Add place").click();
  expect((await body).postDataJSON()).toEqual({
    name: "Fictional ridge",
    latitude: 10.1,
    longitude: 20.6,
  });
  await expect(page.getByText("Place added: Fictional ridge.")).toBeVisible();
  await capture(page, "settings");
  await expectAccessible(page);
  await button(page, "Delete Fictional ridge").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete place" })
    .click();
  await expect(page.getByRole("list", { name: "Places" })).toHaveCount(0);
});

test("shows an answer with each kind of finding", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  const [turn] = exampleRun.turns;
  if (!turn) throw new Error("The example needs a request.");
  const requests = [
    turn,
    { ...turn, number: 2 },
    { ...turn, number: 3, state: "failed" as const, sent_at: null },
    {
      ...turn,
      number: 4,
      state: "failed" as const,
      code: "model_outcome_unknown",
      sent_at: null,
    },
  ];
  service.payloads = requests.map(({ number, state, code, sent_at }) => ({
    number,
    state,
    code,
    sent_at,
    text: "{}",
    bytes: 2,
  }));
  service.states = [
    unanswered("asking"),
    unanswered("working"),
    { ...exampleRun, turns: requests },
  ];
  await page.goto("/analysis");
  await question(page).fill("Could weather help explain this link change?");
  await question(page).press("Control+Enter");
  await expect(page.locator(".run-progress")).toContainText(
    "Waiting for the AI",
  );
  await expect(page.locator(".run-progress")).toContainText(
    "1 minute 15 seconds",
  );
  await expect(send(page)).toBeDisabled();
  await capture(page, "waiting");
  await expect(page).toHaveURL(`/analysis/${THREAD}`);
  await expect(answer(page)).toContainText(
    "AI answer, from what BunnyUI recorded",
  );
  await capture(page, "answer");
  await expect(page.locator(".finding").first()).toBeHidden();
  await openSection(page, FACTS);
  for (const label of [
    "Observed",
    "At the same time",
    "Weather forecast",
    "Possible explanation",
  ])
    await expect(
      page.locator(".finding .status-label").getByText(label, { exact: true }),
    ).toBeVisible();
  await expect(page.getByTestId("series-chart")).toBeVisible();
  await page.getByText("Show the values as a table").click();
  await expect(
    page.getByRole("cell", { name: "Unknown", exact: true }),
  ).toHaveCount(2);
  await expect(
    page.getByRole("link", { name: "Open-Meteo.com" }),
  ).toHaveAttribute("href", "https://open-meteo.com/");
  await expect(page.getByRole("link", { name: "CC BY 4.0" })).toHaveAttribute(
    "href",
    "https://creativecommons.org/licenses/by/4.0/",
  );
  await capture(page, "answer-findings");
  await expectAccessible(page);

  await openSection(page, READS);
  await expect(page.locator(".question-form")).toContainText(
    "Up to three earlier questions and answers go with the next one.",
  );
  await expect(
    page.getByRole("heading", { name: "Model, cost, and data sent" }),
  ).toBeVisible();
  await expect(
    page.getByText("3 requests, of which 1 may not have left."),
  ).toBeVisible();
  await button(page, "Show the data that was sent").focus();
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("region", { name: "Request 1, exact text" }),
  ).toBeFocused();
  // The third request stopped before it left, so it is not among the sent ones.
  await expect(page.locator(".payload")).toHaveCount(3);
  await expect(page.locator(".payload").last()).toContainText(
    "Request 4, which may have left: 2 bytes.",
  );

  // Changed records are used only when the person asks for them.
  await question(page).fill("And now?");
  await send(page).click();
  await expect.poll(() => service.asked.length).toBe(2);
  expect(service.asked[1]).toMatchObject({
    thread_id: THREAD,
    keep_scope: true,
    window: null,
  });
});

for (const [name, previews, fail] of [
  ["a lost reply", 1, (route: Route) => route.abort("failed")],
  [
    "a proxy that gave up",
    1,
    (route: Route) =>
      problem(route, 504, "gateway_timeout", "The service did not answer."),
  ],
  [
    "a preview that is too old",
    2,
    (route: Route) =>
      problem(route, 409, "analysis_preview_expired", "Preview it again."),
  ],
] as const)
  test(`sends a question once after ${name}`, async ({ page }) => {
    const service = new AnalysisService();
    await service.install(page);
    service.startFailures = [fail];
    await page.goto("/analysis");
    await ask(page, "What changed?");
    await expect(page.locator(`[id$="-question-error"]`)).not.toBeEmpty();
    await expect(question(page)).toHaveValue("What changed?");
    await send(page).click();
    await expect(answer(page)).toBeVisible();
    // The same preview starts only one question, although it is sent again.
    expect(service.asked).toHaveLength(previews);
    expect(service.started).toHaveLength(2);
  });

test("starts the same preview after a lost reply and another place", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.startFailures = [(route) => route.abort("failed")];
  await openNodes(page);
  await openPlace(page, "Ask");
  await ask(page, "What changed?");
  await expect(page.locator(`[id$="-question-error"]`)).not.toBeEmpty();
  await openPlace(page, "Map");
  await openPlace(page, "Ask");
  await expect(question(page)).toHaveValue("What changed?");
  await send(page).click();
  await expect(answer(page)).toBeVisible();
  expect(service.asked).toHaveLength(1);
  expect(service.started).toEqual(["fictional-preview", "fictional-preview"]);

  // The same words later are another question.
  await page.getByRole("link", { name: "Ask", exact: true }).click();
  await ask(page, "What changed?");
  await expect.poll(() => service.started.length).toBe(3);
  expect(service.asked).toHaveLength(2);
});

test("sends the question as it was, although another thread opened", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  await page.goto("/analysis");
  await openSection(page, READS);
  await period(page).selectOption({ label: "Last 7 days" });
  const { opened, open } = gate();
  const read = page.waitForRequest(/\/analysis\/availability$/);
  service.available = opened;
  await ask(page, "What changed?");
  await read;
  await openSection(page, "Earlier questions");
  await page.getByRole("link", { name: /An older question/ }).click();
  await expect(answer(page)).toBeVisible();
  open();
  await expect.poll(() => service.started.length).toBe(1);
  expect(service.asked).toHaveLength(1);
  expect(service.asked[0]).toMatchObject({
    thread_id: null,
    keep_scope: false,
    window: { since: expect.any(String), until: expect.any(String) },
  });
  await expect(page).toHaveURL(`/analysis/${OTHER_THREAD}`);
});

test("keeps a question that left while another place was open", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.states = [unanswered("asking")];
  const { opened, open } = gate();
  service.starting = opened;
  await openNodes(page);
  await openPlace(page, "Ask");
  await ask(page, "What changed?");
  await expect.poll(() => service.started.length).toBe(1);
  await openPlace(page, "Map");
  const reply = page.waitForResponse(/\/analysis\/runs$/);
  open();
  await reply;
  // The place now leads to the question itself.
  await page
    .getByRole("navigation", { name: "Main", exact: true })
    .getByRole("link", { name: "Ask", exact: true })
    .click();
  await expect(page.locator(".run-progress")).toBeVisible();
  await expect(question(page)).toHaveValue("");
  expect(service.asked).toHaveLength(1);
});

test("stays in the thread that a person opens during a send", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.states = [unanswered("asking")];
  const { opened, open } = gate();
  service.starting = opened;
  await page.goto("/analysis");
  await ask(page, "What changed?");
  await expect.poll(() => service.started.length).toBe(1);
  await openSection(page, "Earlier questions");
  await page.getByRole("link", { name: /An older question/ }).click();
  await expect(answer(page)).toBeVisible();
  open();
  await expect(question(page)).toHaveValue("");
  await expect(page).toHaveURL(`/analysis/${OTHER_THREAD}`);
  await expect(page.locator(".run")).toHaveCount(1);
  await expect(answer(page)).toBeVisible();
  await backLink(page).click();
  await openSection(page, "Earlier questions");
  await expect(
    page.getByRole("link", { name: /What changed\?.*In progress/ }),
  ).toBeVisible();
});

test("shows an answer although the thread cannot be read", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  service.states = [unanswered("asking"), exampleRun];
  await page.goto("/analysis");
  await ask(page, "What changed?");
  await expect(page.locator(".run-progress")).toBeVisible();
  service.threadFailures = 1;
  await expect(answer(page)).toBeVisible();
  await expect(send(page)).toBeEnabled();
  await expect(page.getByText("The service is not ready.")).toBeVisible();
  await button(page, "Reload").focus();
  await page.keyboard.press("Enter");
  await expect(button(page, "Reload")).toHaveCount(0);
  await expect(question(page)).toBeFocused();
  await expect(answer(page)).toBeVisible();
});

test("keeps deletion in reach when the list of questions cannot be read", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  let broken = true;
  await page.route("**/api/v1/analysis/threads", (route) =>
    broken
      ? problem(route, 503, "service_unavailable", "The list is not ready.")
      : route.fallback(),
  );
  await page.goto(`/analysis/${OTHER_THREAD}`);
  await expect(answer(page)).toBeVisible();
  await openSection(page, READS);
  await expect(button(page, "Delete thread")).toBeVisible();
  await expect(page.getByText("The list is not ready.")).toBeVisible();
  broken = false;
  await button(page, "Reload earlier questions").click();
  await expect(page.getByText(/^BunnyUI deletes this thread on/)).toBeVisible();
  await expect(page.getByText("The list is not ready.")).toHaveCount(0);
});

test("offers to read again after the first read failed", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  service.availabilityFailures = 1;
  await page.goto("/analysis");
  await expect(page.getByText("The service is not ready.")).toBeVisible();
  await expect(send(page)).toBeDisabled();
  await button(page, "Reload").click();
  await expect(send(page)).toBeEnabled();
  await expect(page.getByText("The service is not ready.")).toHaveCount(0);
});

test("stops reading a question that was deleted elsewhere", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.states = [unanswered("asking")];
  await page.goto("/analysis");
  await ask(page, "What changed?");
  await expect(page.locator(".run-progress")).toBeVisible();
  service.deleted = true;
  await expect(
    page.getByText("This question thread does not exist."),
  ).toBeVisible();
  await expect(page).toHaveURL("/analysis");
  await expect(send(page)).toBeEnabled();
  const reads = service.runReads;
  await page.waitForTimeout(3500);
  expect(service.runReads).toBe(reads);
});

test("counts a period back from the time of the question", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  const later = "2026-12-25T09:00:00.000Z";
  service.clocks = ["2026-12-25T00:00:00.000Z", later];
  await page.goto("/analysis");
  await openSection(page, READS);
  await period(page).selectOption({ label: "Last 7 days" });
  await ask(page, "What changed?");
  await expect(answer(page)).toBeVisible();
  expect(service.asked[0]?.window).toEqual({
    since: "2026-12-18T09:00:00.000Z",
    until: later,
  });
});

test("asks again about the subject of the thread", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  service.runs = [exampleRun];
  await page.goto(`/analysis/${THREAD}`);
  await expect(answer(page)).toBeVisible();
  // The scope of the calculated facts is another one.
  await openSection(page, READS);
  await page.getByRole("link", { name: /^Calculated facts/ }).click();
  await period(page).selectOption({ label: "Last 30 days" });
  await page.goBack();
  await openSection(page, READS);
  await button(page, "Use newer records").focus();
  await page.keyboard.press("Enter");
  await expect(period(page)).toBeFocused();
  await expect(scope(page)).toContainText(RIDGE ?? "");
  await expect(period(page)).toHaveValue("1");
});

test("explains why a question cannot be sent", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  service.availability = {
    ...service.availability,
    blocked: "analysis_disabled",
  };
  await page.goto("/analysis");
  const notice = page.getByText("Questions cannot be sent now");
  await expect(notice).toBeVisible();
  await expect(send(page)).toBeDisabled();
  await capture(page, "blocked");
  await expectAccessible(page);
  await openSection(page, READS);
  await page.getByRole("link", { name: /^Calculated facts/ }).click();
  await expect(page).toHaveURL("/analysis/facts");
});

for (const [name, run, text] of [
  [
    "refused",
    unanswered("incomplete", "analysis_answer_refused"),
    "did not pass BunnyUI's checks",
  ],
  [
    "failed",
    unanswered("failed", "model_outcome_unknown"),
    "does not know whether the AI replied",
  ],
] as const)
  test(`keeps the facts of a ${name} question`, async ({ page }) => {
    const service = new AnalysisService();
    await service.install(page);
    service.states = [run];
    await page.goto("/analysis");
    await ask(page, "What changed?");
    await expect(page.getByText("No answer", { exact: true })).toBeVisible();
    await expect(page.locator("main")).toContainText(text);
    await expect(
      page.getByRole("listitem", {
        name: `Evidence E1: Change of the median SNR, ${RIDGE}`,
      }),
    ).toBeVisible();
    await expect(send(page)).toBeEnabled();
    await capture(page, name);
    await expectAccessible(page);
  });

test("cancels a question and keeps the keyboard in the form", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.states = [unanswered("asking")];
  await page.goto("/analysis");
  await ask(page, "What changed?");
  await button(page, "Cancel question").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Question canceled")).toBeVisible();
  await expect(question(page)).toBeFocused();
  expect(service.canceled).toEqual(["fictional-run-1"]);
  await backLink(page).click();
  await openSection(page, "Earlier questions");
  await expect(
    page.getByRole("link", { name: /What changed\?.*Canceled/ }),
  ).toBeVisible();
});

test("asks a suggested question with one press and keeps typed text", async ({
  page,
}) => {
  const service = new AnalysisService();
  await service.install(page);
  service.startFailures = [(route) => route.abort("failed")];
  await page.goto("/analysis");
  // One press asks, so what leaves and what it can cost stand before the press.
  await expect(page.locator("#main .lede")).toHaveText(
    "Your question and calculated facts go to OpenRouter, with stand-ins such as Node-1 for the names of radios. Each question costs money, at most $1.00.",
  );
  await question(page).fill("My own words");
  const suggested = page
    .getByRole("list", { name: "Suggested questions" })
    .getByRole("button");
  await expect(suggested).toHaveCount(3);
  const hears = suggested.filter({ hasText: "Which radio hears the most?" });
  // The answer is lost, so the second press starts the same question.
  await hears.click();
  await expect(page.locator(`[id$="-question-error"]`)).not.toBeEmpty();
  await expect(question(page)).toHaveValue("My own words");
  await hears.click();
  await expect(answer(page)).toBeVisible();
  await expect(question(page)).toHaveValue("My own words");
  expect(service.asked).toMatchObject([
    { question: "Which radio hears the most?", thread_id: null },
  ]);
  expect(service.started).toEqual(["fictional-preview", "fictional-preview"]);
});

test("names the provider step when no AI is set up", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  service.availability = {
    ...service.availability,
    blocked: "provider_not_configured",
  };
  await page.goto("/analysis");
  await expect(page.getByText("Set up AI to ask questions")).toBeVisible();
  await expect(question(page)).toHaveCount(0);
  await openSection(page, READS);
  await expect(button(page, "Show what would be sent")).toBeDisabled();
  await capture(page, "no-provider");
  await expectAccessible(page);
  await page.getByRole("link", { name: "Set up AI", exact: true }).click();
  await expect(page).toHaveURL("/settings/analysis");
});

test("reports a refused preview beside the question", async ({ page }) => {
  const service = new AnalysisService();
  await service.install(page);
  await page.route("**/api/v1/analysis/preview", (route) =>
    problem(route, 409, "analysis_busy", "Two questions are already running."),
  );
  await page.goto("/analysis");
  await send(page).click();
  await expect(page.getByText("Enter a question.")).toBeVisible();
  await expect(question(page)).toBeFocused();
  await ask(page, "What changed?");
  await expect(
    page.getByText("Two questions are already running."),
  ).toBeVisible();
  await expect(question(page)).toHaveValue("What changed?");
  expect(service.started).toEqual([]);
});

test("hides analysis from an account without the permission", async ({
  page,
}) => {
  let reads = 0;
  await page.route("**/api/v1/analysis/**", (route) => {
    reads += 1;
    return route.fallback();
  });
  await withPermissions(page, ["observe:read"]);
  await openNodes(page);
  await page
    .locator(".radio-rows")
    .getByRole("button", { name: new RegExp(NODE) })
    .click();
  await expect(await openInspector(page)).toBeVisible();
  await expect(button(page, "Ask AI about this")).toHaveCount(0);
  await page.goto("/analysis");
  await expect(page.locator("main")).toContainText(
    "This page needs an account that can ask questions about the mesh and see radios and the map.",
  );
  expect(reads).toBe(0);
});

for (const [label, width, height] of [
  ["320", 320, 800],
  ["zoom-200", 720, 500],
] as const)
  test(`reflows a question and its answer at ${label}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const service = new AnalysisService();
    await service.install(page);
    service.runs = [exampleRun];
    await page.goto(`/analysis/${THREAD}`);
    await expect(answer(page)).toBeVisible();
    await capture(page, `answer-${label}`);
    await expectAccessible(page);
    await openNodes(page);
    await tabTo(backLink(page));
    await page.keyboard.press("Enter");
    await tabTo(page.getByRole("link", { name: "Ask", exact: true }));
    await page.keyboard.press("Enter");
    await expect(askHeading(page)).toBeFocused();
    await capture(page, `panel-${label}`, false);
    await expectAccessible(page);

    // The complete path of a question needs no mouse.
    await tabTo(question(page));
    await page.keyboard.type("What changed?");
    await tabTo(send(page));
    await page.keyboard.press("Enter");
    const citation = page.locator(".answer-box .citation").first();
    await expect(citation).toBeVisible();
    await expect(question(page)).toBeFocused();
    await tabTo(citation, "Shift+Tab");
    await page.keyboard.press("Enter");
    const focused = page.locator(".evidence-item:focus");
    await expect(focused).toBeInViewport();
    const cited = page.locator(`[id="${await focused.getAttribute("id")}"]`);
    await tabTo(cited.getByRole("button", { name: "Back to the answer" }));
    await page.keyboard.press("Enter");
    await expect(citation).toBeFocused();
    await expect(citation).toBeInViewport();
    expect(await isBodyFocused(page)).toBe(false);
    await expectAccessible(page);
  });

test.describe("on a touch screen", () => {
  test.use({ hasTouch: true, isMobile: true });

  test("keeps the lines of an answer together around its links", async ({
    page,
  }) => {
    const service = new AnalysisService();
    await service.install(page);
    service.runs = [exampleRun];
    await page.goto(`/analysis/${THREAD}`);
    const link = answer(page).locator(".citation").first();
    await expect(link).toBeVisible();
    const sizes = await link.evaluate((element) => ({
      coarse: matchMedia("(pointer: coarse)").matches,
      line: Number.parseFloat(
        getComputedStyle(element.parentElement ?? element).lineHeight,
      ),
      link: element.getBoundingClientRect().height,
      finger: Number.parseFloat(getComputedStyle(element, "::after").height),
    }));
    expect(sizes.coarse).toBe(true);
    expect(sizes.link).toBeLessThanOrEqual(sizes.line);
    expect(sizes.finger).toBeGreaterThan(sizes.link + 6);
  });
});

test("shows each state in the design reference", async ({ page }) => {
  await page.goto("/catalog");
  const examples = page
    .getByRole("heading", {
      name: "An answer never looks more certain than its evidence",
    })
    .locator("..");
  await expect(examples.locator(".run")).toHaveCount(5);
  await expect(examples.locator(".finding")).toHaveCount(4);
});
