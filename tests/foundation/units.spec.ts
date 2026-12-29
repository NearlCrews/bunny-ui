import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type { NodeData } from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { expectAccessible, expectSimple, settled } from "./page-checks";
import { minutesAgo, openMap, radio, serve } from "./radio-mesh";
import { definition, RULE, RuleService } from "./rules-mock";
import { openSettings, selectionPanel } from "./workspace-controls";

const IMPERIAL = "Miles and Fahrenheit";
const METRIC = "Kilometers and Celsius";
let session: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.use({ viewport: { width: 1440, height: 900 }, locale: "en-US" });

test.beforeAll(async ({ request }) => {
  session = await signInFixture(request);
});

test.beforeEach(async ({ context }) => {
  await context.addCookies(session.cookies);
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
});

test.afterEach(async ({ context }) => {
  await context.unrouteAll({ behavior: "wait" });
});

const unit = (page: Page, name: string) =>
  page
    .getByRole("group", { name: "Units", exact: true })
    .getByRole("radio", { name, exact: true });
const scale = (page: Page) => page.locator(".maplibregl-ctrl-scale");
const groupSize = (page: Page) => page.locator(".renderer-group-label output");
const reading = (page: Page, name: string) =>
  selectionPanel(page).locator(`[data-metric-name="${name}"]`);

/** More radios than the 25 that need no groups, about a kilometer apart. */
const nodes = [
  radio("creek", "Creek", [-83, 42], {
    position: {
      longitude: -83,
      latitude: 42,
      origin: "reported",
      observed_at: minutesAgo(5),
      freshness: "fresh",
      precision_m: 2_915,
    },
  }),
  ...Array.from({ length: 30 }, (_, index) =>
    radio(`other-${index}`, `Other ${index}`, [
      -83 + (index % 6) * 0.012,
      42.01 + Math.floor(index / 6) * 0.009,
    ]),
  ),
];

const telemetry = (
  [
    ["temperature", 268.15, "K"],
    ["pressure", 101_325, "Pa"],
    ["wind_speed", 0, "m/s"],
    ["voltage", 4.12, "V"],
  ] as const
).map(([name, value, measure]) => ({
  name,
  value,
  unit: measure,
  received_at: minutesAgo(5),
  source_id: "src-1",
  ingest_class: "live" as const,
  age_unknown: false,
}));

async function serveRadios(page: Page): Promise<void> {
  await serve(page, { nodes });
  await page.route("**/api/v1/nodes/creek/data", (route) =>
    route.fulfill({
      json: {
        node_id: "creek",
        native_id: "!1a2b3c4d",
        identity_state: "unverified",
        latest_metadata_at: minutesAgo(5),
        notes: [],
        telemetry,
      } satisfies NodeData,
    }),
  );
}

const creek = (tool: string): string =>
  `/map?selected_kind=node&selected=creek&selected_page=${tool}`;

test("changes the scale and the group size at once, and keeps the choice", async ({
  page,
}) => {
  await serveRadios(page);
  await openMap(page);
  await expect(scale(page)).toHaveText(/^[\d.]+\s*(ft|mi)$/);
  await expect(groupSize(page)).toHaveText(/(feet|miles?)$/);

  // The map stays beside the page in a wide window.
  await openSettings(page, "Appearance");
  await expect(unit(page, "Match the region of this browser")).toBeChecked();
  await expectSimple(page);
  await expectAccessible(page);
  await unit(page, METRIC).check();
  await expect(scale(page)).toHaveText(/^[\d.]+\s*k?m$/);
  await expect(groupSize(page)).toHaveText(/(kilo)?meters?$/);

  await page.reload();
  await expect(unit(page, METRIC)).toBeChecked();
  await expect(scale(page)).toHaveText(/^[\d.]+\s*k?m$/);

  await unit(page, "Match the region of this browser").check();
  await expect(scale(page)).toHaveText(/^[\d.]+\s*(ft|mi)$/);
  expect(
    await page.evaluate(() => localStorage.getItem("bunnyui.units")),
  ).toBeNull();
});

test("changes the open pages of a radio in other tabs", async ({
  page,
  context,
}) => {
  const [details, place] = [await context.newPage(), await context.newPage()];
  for (const tab of [page, details, place]) await serveRadios(tab);
  await page.goto("/settings/appearance");
  await details.goto(creek("details"));
  await place.goto(creek("place"));
  const exactness = selectionPanel(place);

  await expect(reading(details, "temperature")).toContainText("23 °F");
  await expect(reading(details, "pressure")).toContainText("29.92 inHg");
  await expect(reading(details, "wind_speed")).toContainText("0 mph");
  await expect(exactness).toContainText("Within about 1.8 mi");

  await unit(page, METRIC).check();
  await expect(reading(details, "temperature")).toContainText("-5 °C");
  await expect(reading(details, "pressure")).toContainText("1,013.3 hPa");
  await expect(reading(details, "wind_speed")).toContainText("0 m/s");
  await expect(exactness).toContainText("Within about 2.9 km");
  // A radio value has one system.
  await expect(reading(details, "voltage")).toContainText("4.12 V");

  await unit(page, IMPERIAL).check();
  await expect(reading(details, "temperature")).toContainText("23 °F");
  await expect(exactness).toContainText("Within about 1.8 mi");
});

test("shows a limit in the chosen units, and never rounds what is stored", async ({
  page,
}) => {
  // A value that neither system shows with all of its digits.
  const stored = 295.153_712;
  const service = new RuleService();
  service.draft = {
    ...definition(),
    trigger: {
      kind: "threshold",
      metric: "temperature",
      direction: "above",
      value: stored,
      clear_value: 290.15,
    },
  };
  await service.install(page);
  const limit = (symbol: string) =>
    page.getByLabel(`Limit (${symbol})`, { exact: true });
  let saves = 0;
  const save = async () => {
    await page
      .getByRole("button", { name: "Save changes", exact: true })
      .click();
    saves += 1;
    await expect
      .poll(() => service.writes.filter(({ call }) => call === "save").length)
      .toBe(saves);
    await page.getByRole("link", { name: /^Edit rule/ }).click();
    return service.draft.trigger;
  };
  await page.goto(`/rules/${RULE}/edit`);
  await expect(limit("°F")).toHaveValue("71.6067");
  await page.getByLabel("Rule name", { exact: true }).fill("Another name");
  expect(await save()).toMatchObject({ value: stored, clear_value: 290.15 });

  await limit("°F").fill("33");
  await limit("°F").blur();
  expect(await save()).toMatchObject({ value: 273.705_556 });
  await expect(limit("°F")).toHaveValue("33");

  await page.goto("/settings/appearance");
  await unit(page, METRIC).check();
  await page.goto(`/rules/${RULE}/edit`);
  await expect(limit("°C")).toHaveValue("0.5556");
});

for (const [locale, map, temperature] of [
  ["de-DE", /^[\d.]+\s*k?m$/, "-5 °C"],
  // Roads in miles, and temperatures in degrees Celsius.
  ["en-GB", /^[\d.]+\s*(ft|mi)$/, "-5 °C"],
] as const)
  test.describe(`a browser in ${locale}`, () => {
    test.use({ locale });

    test("starts with the units of its region", async ({ page }) => {
      await serveRadios(page);
      await page.goto(creek("details"));
      await settled(page);
      await expect(scale(page)).toHaveText(map);
      await expect(reading(page, "temperature")).toContainText(temperature);
    });
  });
