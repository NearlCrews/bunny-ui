import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type { WorkspaceNode } from "../../contracts/foundation-client/types.gen";
import { mockKey } from "./commands-mock";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { expectAccessible, expectReflow } from "./page-checks";
import {
  change,
  leaving,
  minutesAgo,
  openMap,
  own,
  pressCenter,
  radio,
  serve,
  serveOne,
} from "./radio-mesh";
import {
  backLink,
  clearCenter,
  legendButton,
  mapOptions,
  openAdvanced,
  openDetails,
  openMapOptions,
  openPlace,
  radioRow,
  selectionHeading,
  selectionPanel,
  showAllRadios,
} from "./workspace-controls";
import { makeLink } from "./workspace-data";

const KM_PER_DEGREE = 111.195;
const KM_PER_MILE = 1.609344;
let session: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.use({ viewport: { width: 1440, height: 900 }, locale: "en-US" });

test.beforeAll(async ({ request }) => {
  session = await signInFixture(request);
});

test.beforeEach(async ({ context, page }) => {
  await context.addCookies(session.cookies);
  await page.addInitScript(() => {
    localStorage.setItem("bunnyui.basemap", "none");
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const groupButton = (page: Page) => page.locator(".renderer-group > summary");

test("lists a small mesh, opens a radio, and says how it is", async ({
  page,
}) => {
  await serve(page, {
    nodes: [
      own,
      radio("creek", "Creek", [-83.02, 42.01], {
        battery: {
          level: 0.12,
          external_power: false,
          observed_at: minutesAgo(20),
        },
      }),
      radio("dune", "Dune", [-82.98, 42.02], {
        last_heard: minutesAgo(90),
        heard_snr_db: -18,
        watched: true,
      }),
    ],
  });
  await openMap(page);
  await expect(page.locator("#page-heading")).toHaveText("2 radios nearby");
  await expect(page.locator(".radio-summary")).toHaveText(
    "1 heard in the last hour. One battery is low.",
  );
  // The radio that needs a look comes first, and the own radio is not a find.
  await expect(page.locator(".radio-rows button")).toHaveText([
    /Creek\s*Battery is low\s*Needs a look:\s*12%/,
    /Dune\s*Heard directly, weak\s*1 h ago/,
  ]);
  await expect(
    page.getByRole("searchbox", { name: "Find a radio" }),
  ).toHaveCount(0);
  // So few radios have nothing to group.
  await expect(groupButton(page)).toHaveCount(0);
  await expectAccessible(page);

  await radioRow(page, /Dune/).click();
  await expect(selectionHeading(page)).toBeFocused();
  await expect(selectionPanel(page).locator(".fact-rows")).toContainText(
    /Last heard\s*1 hour ago\s*Battery\s*Not reported\s*Connection\s*Heard directly, weak/,
  );
  await expect(
    selectionPanel(page).getByRole("button", { name: "Stop watching" }),
  ).toBeVisible();
  await expect(
    selectionPanel(page).locator("details.advanced"),
  ).not.toHaveAttribute("open");
  await expectAccessible(page);
  await backLink(page).click();
  await expect(radioRow(page, /Dune/)).toBeFocused();

  await page.setViewportSize({ width: 320, height: 800 });
  await expectReflow(page);
  await expectAccessible(page);
});

test("starts the button that traces a route where the heading starts", async ({
  page,
}) => {
  await serve(page, { nodes: [own, radio("dune", "Dune", [-82.98, 42.02])] });
  await openMap(page);
  await radioRow(page, /Dune/).click();
  await expect(selectionHeading(page)).toHaveText("Dune");
  const trace = selectionPanel(page).getByRole("button", {
    name: "Send traceroute over radio",
    exact: true,
  });
  await expect(trace).toBeVisible();
  const [button, title] = await Promise.all([
    trace.boundingBox(),
    selectionHeading(page).boundingBox(),
  ]);
  if (!button || !title) throw new Error("No button or heading");
  expect(Math.abs(button.x - title.x)).toBeLessThanOrEqual(1);
  // Without a visible border, only the indented words would show where it starts.
  await expect(trace).not.toHaveCSS("border-left-color", "rgba(0, 0, 0, 0)");
  await expect(trace).not.toHaveCSS("border-left-width", "0px");
});

/** Each field stands below the one before it. A row with two of them has two edges. */
async function expectOneColumn(form: Locator, fields: number): Promise<void> {
  const shown = form
    .locator("select, input:not([type=checkbox], [type=radio])")
    .filter({ visible: true });
  await expect(shown).toHaveCount(fields);
  const edges = await shown.evaluateAll((items) =>
    items.map((item) => item.getBoundingClientRect().left),
  );
  expect(
    Math.max(...edges) - Math.min(...edges),
    `left edges ${edges}`,
  ).toBeLessThanOrEqual(1);
}

test("has the filters of the traffic and the fields of the history in one column", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await serve(page, { nodes: [own] });
  await page.goto("/traffic");
  await openMapOptions(page);
  await expectOneColumn(page.getByRole("form", { name: "Mesh filters" }), 6);
  await page.goto("/settings/storage");
  await openAdvanced(page);
  // What is counted, and the first and the last day.
  await expectOneColumn(
    page.getByTestId("history-statistics").locator("form"),
    3,
  );
});

test("finds one radio among many, and lists all of them", async ({ page }) => {
  const nodes = Array.from({ length: 70 }, (_, index) =>
    radio(
      `field-${index}`,
      `Field ${String(index).padStart(2, "0")}`,
      [-83 + (index % 10) * 0.05, 42 + Math.floor(index / 10) * 0.05],
      {
        last_heard: minutesAgo(index + 1),
        native_id: `!0000${String(index).padStart(4, "0")}`,
        watched: index === 3,
      },
    ),
  );
  const answer = await serve(page, { nodes: [own, ...nodes] });
  await openMap(page);
  await expect(page.locator("#page-heading")).toHaveText("70 radios");
  await expect(
    page.getByRole("list", { name: "Most recent" }).getByRole("button"),
  ).toHaveCount(5);

  const search = page.getByRole("searchbox", { name: "Find a radio" });
  await search.fill("!00000042");
  const matches = page.getByRole("list", { name: "Radios that match" });
  await expect(matches.getByRole("button")).toHaveText([/^\s*Field 42/]);
  await expect(page.locator(".radio-search-result")).toHaveText(
    "1 radio matches.",
  );
  await search.fill("nobody");
  await expect(page.locator(".radio-search-result")).toHaveText(
    "No radio has this name or ID.",
  );
  // The field stays while it holds text, also when only a few radios are left.
  await search.fill("Field 42");
  await change(page, answer, {
    data: { nodes: [own, ...nodes.slice(40, 45)] },
  });
  // The count comes from the server, which the mock leaves as it was.
  await expect(page.locator("#page-heading")).toHaveText(/ radios nearby$/);
  await expect(search).toHaveValue("Field 42");
  await expect(matches.getByRole("button")).toHaveCount(1);
  await change(page, answer, { data: { nodes: [own, ...nodes] } });
  await expect(page.locator("#page-heading")).toHaveText("70 radios");
  await search.fill("");

  await page.getByRole("link", { name: "Show all 70", exact: true }).click();
  await expect(page).toHaveURL(/\/nodes$/);
  // With the own radio, which has its own list.
  await expect(
    page.getByRole("radio", { name: "Every radio (71)", exact: true }),
  ).toBeChecked();
  const rows = page
    .getByRole("list", { name: "Radios", exact: true })
    .getByRole("button");
  await expect(rows).toHaveCount(50);
  await page.getByRole("button", { name: "Show 20 more", exact: true }).click();
  await expect(rows).toHaveCount(70);
  await expect(
    page.getByRole("list", { name: "Your radios" }).getByRole("button"),
  ).toHaveText([/Attic\s*Your radio/]);
  await page.getByRole("radio", { name: "The radios I watch" }).check();
  await expect(rows).toHaveText([/Field 03/]);
  await expectAccessible(page);
  await backLink(page).click();
  await expect(page.locator("#page-heading")).toHaveText("70 radios");
});

test("says who hears whom on a connection, and opens its two radios", async ({
  page,
}) => {
  await serve(page, {
    nodes: [own, radio("barn", "Barn", [-83.05, 42])],
    links: [
      makeLink(1, { transmitter: "barn", receiver: "own", snr_db: 3 }),
      makeLink(2, {
        transmitter: "own",
        receiver: "barn",
        reporter: "barn",
        evidence: "reported_neighbor",
        snr_db: -18,
      }),
      // An older report of the same direction says nothing about now.
      makeLink(3, {
        transmitter: "barn",
        receiver: "own",
        evidence: "reported_neighbor",
        snr_db: -20,
        observed_at: minutesAgo(20 * 60),
      }),
    ],
  });
  await openMap(page);
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-visible-link-count",
    "1",
  );
  // The line lies between its two radios, in the middle of the picture.
  await page
    .locator(".renderer-canvas")
    .click({ position: await clearCenter(page) });
  await expect(selectionHeading(page)).toHaveText(
    /Barn and Attic|Attic and Barn/,
  );
  await expect(selectionPanel(page)).toContainText("Attic hears Barn well.");
  await expect(selectionPanel(page)).toContainText(
    "Barn hears Attic only faintly.",
  );
  await expect(selectionPanel(page)).toContainText(
    "Last noticed 20 minutes ago.",
  );
  await expectAccessible(page);
  await page
    .getByRole("list", { name: "The two radios" })
    .getByRole("button", { name: /Barn/ })
    .click();
  await expect(selectionHeading(page)).toHaveText("Barn");
});

test("filters the map by radio and MQTT while keeping the markers", async ({
  page,
}) => {
  const mqtt = {
    evidence: "traceroute_mqtt",
    snr_db: null,
    known_signal_samples: 0,
  };
  await serve(page, {
    nodes: [
      own,
      radio("barn", "Barn", [-83.05, 42]),
      radio("shed", "Shed", [-83.01, 42.02]),
      radio("ridge", "Ridge", [-82.96, 42.01]),
    ],
    links: [
      makeLink(1, { transmitter: "own", receiver: "barn" }),
      makeLink(2, { transmitter: "own", receiver: "shed" }),
      makeLink(3, { ...mqtt, transmitter: "own", receiver: "barn" }),
      makeLink(4, { ...mqtt, transmitter: "own", receiver: "ridge" }),
    ],
  });
  await openMap(page);
  const map = page.getByTestId("renderer-surface");
  await expect(map).toHaveAttribute("data-visible-link-count", "3");
  await page.getByRole("button", { name: "Pause live updates" }).click();

  const control = legendButton(page);
  const controls = page.getByRole("group", { name: "Controls of the map" });
  for (const button of await controls.locator("[data-tip]").all()) {
    await button.hover();
    await expect
      .poll(() =>
        button.evaluate(
          (element) => getComputedStyle(element, "::after").visibility,
        ),
      )
      .toBe("visible");
  }
  await page.getByRole("button", { name: "Zoom out map" }).focus();
  await page.keyboard.press("Tab");
  await expect(control).toBeFocused();
  await expect
    .poll(() =>
      control.evaluate(
        (element) => getComputedStyle(element, "::after").visibility,
      ),
    )
    .toBe("visible");
  await page.keyboard.press("Enter");
  const overRadio = page.getByRole("switch", {
    name: "Radio lines",
    exact: true,
  });
  const overMqtt = page.getByRole("switch", {
    name: "MQTT lines",
    exact: true,
  });
  await expect(overRadio).toBeChecked();
  await expect(overMqtt).toBeChecked();

  await overMqtt.uncheck();
  await expect(map).toHaveAttribute("data-visible-link-count", "2");
  await overRadio.focus();
  await page.keyboard.press("Space");
  await expect(map).toHaveAttribute("data-visible-link-count", "0");
  await expect(map).toHaveAttribute("data-visible-node-count", "4");
  await overMqtt.check();
  await expect(map).toHaveAttribute("data-visible-link-count", "2");
  await expect(
    page.getByRole("button", { name: "Resume live updates" }),
  ).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(overMqtt).toBeHidden();
  await expect(control).toBeFocused();

  await page.reload();
  await expect(map).toHaveAttribute("data-ready", "true");
  await expect(map).toHaveAttribute("data-visible-link-count", "2");
  await control.click();
  await expect(overRadio).not.toBeChecked();
  await expect(overMqtt).toBeChecked();
  await overRadio.check();
  await expect(map).toHaveAttribute("data-visible-link-count", "3");
});

test("keeps map traffic controls usable on a compact screen", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await serve(page, { nodes: pairs(7, 42)[0] });
  await openMap(page);
  const controls = page.getByRole("group", { name: "Controls of the map" });
  const control = legendButton(page);
  const bounds = await controls.boundingBox();
  expect(bounds).not.toBeNull();
  if (bounds) {
    expect(bounds.x).toBeGreaterThanOrEqual(0);
    expect(bounds.y).toBeGreaterThanOrEqual(0);
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(320);
  }
  await control.click();
  const overMqtt = page.getByRole("switch", {
    name: "MQTT lines",
    exact: true,
  });
  await expect(overMqtt).toBeInViewport({ ratio: 1 });
  await overMqtt.uncheck();
  await expect(overMqtt).not.toBeChecked();
  await expectAccessible(page);
  await page.setViewportSize({ width: 320, height: 400 });
  await expect(control).toBeInViewport({ ratio: 1 });
  await control.click();
  await expect(overMqtt).toBeHidden();
  await control.click();
  // The legend is taller than this window, so its last switch is one scroll away.
  await overMqtt.focus();
  await expect(overMqtt).toBeInViewport({ ratio: 0.95 });
  await groupButton(page).click();
  await expect(overMqtt).toBeHidden();
  await expect(
    page.getByRole("slider", { name: "Group radios within" }),
  ).toBeVisible();
});

test("says that a line went over MQTT, and claims no signal for it", async ({
  page,
}) => {
  const hop = {
    evidence: "traceroute_mqtt",
    snr_db: null,
    known_signal_samples: 0,
  };
  await serve(page, {
    nodes: [own, radio("barn", "Barn", [-83.05, 42])],
    links: [
      makeLink(1, { ...hop, transmitter: "own", receiver: "barn" }),
      makeLink(2, { ...hop, transmitter: "barn", receiver: "own" }),
      makeLink(3, { transmitter: "own", receiver: "barn" }),
    ],
  });
  await openMap(page);
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-visible-link-count",
    "1",
  );
  const map = page.getByTestId("renderer-surface");
  const revision = await map.getAttribute("data-rendered-revision");
  const control = legendButton(page);
  await control.click();
  await page
    .getByRole("switch", { name: "Radio lines", exact: true })
    .uncheck();
  await expect(map).not.toHaveAttribute(
    "data-rendered-revision",
    revision ?? "",
  );
  await page.keyboard.press("Escape");
  await page
    .locator(".renderer-canvas")
    .click({ position: await clearCenter(page) });
  const panel = selectionPanel(page);
  await expect(panel).toContainText(
    /A route went between (Attic and Barn|Barn and Attic) over MQTT, not by radio\./,
  );
  await expect(panel).not.toContainText(/hears|signal/i);
  await expectAccessible(page);
});

test("shows only times that stay true while the own radio is lost", async ({
  page,
}) => {
  const answer = await serve(
    page,
    {
      nodes: [
        own,
        radio("creek", "Creek", [-83.02, 42.01], {
          position: {
            longitude: -83.02,
            latitude: 42.01,
            origin: "reported",
            observed_at: minutesAgo(180),
            freshness: "stale",
            precision_m: null,
          },
        }),
      ],
    },
    "retrying",
  );
  await openMap(page);
  const notice = page.locator(".connection-notice");
  await expect(notice).toContainText("Attic is disconnected");
  await expect(
    notice.getByRole("link", { name: "Help me fix it" }),
  ).toHaveAttribute("href", "/sources");
  await expect(page.locator(".radio-summary")).toHaveText(
    /^Nothing new since \d+:\d\d [AP]M\.$/,
  );
  await expect(radioRow(page, /Attic/)).toContainText("Disconnected");
  await expect(radioRow(page, /Creek/)).toContainText(/\d+:\d\d [AP]M/);
  await expect(page.locator("#main")).not.toContainText("ago");
  await expectAccessible(page);
  await radioRow(page, /Creek/).click();
  await expect(selectionPanel(page).locator(".fact-rows")).toContainText(
    /Place on the map\s*From \d+:\d\d [AP]M/,
  );
  await expect(page.locator("#main")).not.toContainText("ago");
  await backLink(page).click();

  await change(page, answer, { source: "connected" });
  await expect(radioRow(page, /Creek/)).toContainText("5 min ago");
});

test("says what to do while the mesh is quiet", async ({ page }) => {
  await serve(page, { nodes: [own] });
  await openMap(page);
  await expect(page.locator("#page-heading")).toHaveText(
    "Listening for radios",
  );
  await expect(page.locator(".quiet-mesh")).toContainText(
    "Attic is connected.",
  );
  await expect(
    page.getByRole("list", { name: "Your radio" }).getByRole("button"),
  ).toHaveText([/Attic/]);
  await expect(mapOptions(page)).toHaveCount(0);
  await expect(groupButton(page)).toHaveCount(0);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Say hello to the mesh" }).click();
  await expect(page).toHaveURL(/\/messages/);
});

test("asks for the place of the own radio also while the mesh is quiet", async ({
  page,
}) => {
  await serve(page, { nodes: [{ ...own, position: null }] });
  await openMap(page);
  await expect(page.locator("#main")).toContainText("Attic is not on the map");
});

test("offers a greeting only when a radio can send it", async ({ page }) => {
  const answer = await serve(page, { nodes: [own] }, "subscribed");
  await openMap(page);
  const hello = page.getByRole("button", { name: "Say hello to the mesh" });
  await expect(page.locator("#page-heading")).toHaveText(
    "Listening for radios",
  );
  await expect(hello).toHaveCount(0);
  await change(page, answer, { source: "connected" });
  await expect(hello).toBeVisible();
});

test("counts the person's own radios among those they watch and those that need a look", async ({
  page,
}) => {
  await serve(
    page,
    {
      nodes: [
        { ...own, watched: true },
        radio("creek", "Creek", [-83.02, 42.01]),
        // Only the end of a link, which the filters did not find.
        radio("end", "Far end", [-83.1, 42.1], {
          watched: true,
          context_only: true,
        }),
      ],
    },
    "retrying",
  );
  await page.goto("/nodes");
  const rows = page
    .getByRole("list", { name: "Radios", exact: true })
    .getByRole("button");
  await expect(rows).toHaveText([/Creek/]);
  await expect(
    page.getByRole("radio", { name: "Every radio (3)", exact: true }),
  ).toBeChecked();
  await page.getByRole("radio", { name: "The radios I watch" }).check();
  await expect(rows).toHaveText([/Attic/]);
  await page.getByRole("radio", { name: "Radios that need a look" }).check();
  await expect(rows).toHaveText([/Attic\s*Disconnected/]);
});

test("says how many radios need a look when the list shows only some", async ({
  page,
}) => {
  const radios = (low: number): WorkspaceNode[] => [
    own,
    ...Array.from({ length: 12 }, (_, index) =>
      radio(`radio-${index}`, `Radio ${index}`, null, {
        battery: {
          level: index < low ? 0.1 : 0.9,
          external_power: false,
          observed_at: minutesAgo(5),
        },
      }),
    ),
  ];
  const answer = await serve(page, { nodes: radios(4) });
  await openMap(page);
  const looking = (count: number) =>
    page
      .getByRole("list", { name: `Needs a look (${count})` })
      .getByRole("button");
  await expect(looking(4)).toHaveCount(3);
  await looking(4).nth(1).focus();
  await change(page, answer, { data: { nodes: radios(5) } });
  await expect(looking(5)).toHaveCount(3);
  await expect(looking(5).nth(1)).toBeFocused();

  // The answer has only a part of a very large mesh, so the server searches all of it.
  const asked: string[] = [];
  await page.route("**/api/v1/workspace/nodes?**", (route) => {
    const text = new URL(route.request().url()).searchParams.get("search");
    asked.push(text ?? "");
    const items =
      text === "Far"
        ? [
            radio("far", "Far away", [-83.2, 42.2], {
              last_heard: minutesAgo(180),
            }),
          ]
        : [];
    return route.fulfill({ json: { items, total: items.length } });
  });
  answer.data.bounds = { ...answer.data.bounds, nodes_truncated: true };
  await change(page, answer, {});
  const result = page.locator(".radio-search-result");
  const search = page.getByRole("searchbox", { name: "Find a radio" });
  await search.fill("Far");
  await expect(result).toHaveText("1 radio matches.");
  await expect(
    page
      .getByRole("list", { name: "Radios that match" })
      .getByRole("button", { name: /Far away/ }),
  ).toBeVisible();
  await search.fill("nobody");
  await expect(result).toHaveText("No radio has this name or ID.");
  expect(asked).toEqual(["Far", "nobody"]);

  // The search follows a filter, and leaves out what the filter leaves out.
  await search.fill("Far");
  await expect(result).toHaveText("1 radio matches.");
  const options = await openMapOptions(page);
  await options.getByRole("slider", { name: /^Show radios heard in/ }).focus();
  await page.keyboard.press("Home");
  await expect(result).toHaveText("No radio in this list has this name or ID.");
  expect(asked).toEqual(["Far", "nobody", "Far", "Far"]);
});

test("says when the links of one radio in a very large mesh could not be loaded", async ({
  page,
}) => {
  const answer = await serve(page, {
    nodes: [own, radio("barn", "Barn", [-83.05, 42])],
    links: [makeLink(1, { transmitter: "barn", receiver: "own" })],
  });
  answer.data.bounds = {
    ...answer.data.bounds,
    links_truncated: true,
    total_links: 12_000,
  };
  let broken = true;
  await page.route("**/api/v1/workspace?**node=barn**", (route) =>
    broken
      ? route.fulfill({ status: 500, json: { detail: "unavailable" } })
      : route.fallback(),
  );
  await page.goto("/links");
  const note = page.getByText("These links come from 1 of 12,000 reports");
  const failed = page.getByRole("alert").filter({
    hasText: "BunnyUI could not load every link of this radio",
  });
  await expect(note).toBeVisible();
  const choice = page.getByLabel("Show links of", { exact: true });
  await choice.fill("Barn");
  await choice.press("ArrowDown");
  await choice.press("Enter");
  await expect(failed).toBeVisible();
  await expect(note).toBeHidden();
  broken = false;
  await change(page, answer, {});
  await expect(failed).toBeHidden();
});

test("keeps the rows while the focus moves through them, and stays where a person went", async ({
  page,
}) => {
  const answer = await serve(page, {
    nodes: [
      own,
      radio("creek", "Creek", [-83.02, 42.01], { last_heard: minutesAgo(1) }),
      radio("dune", "Dune", [-82.98, 42.02], { last_heard: minutesAgo(2) }),
    ],
  });
  await openMap(page);
  const rows = page.locator(".radio-groups .radio-rows button");
  await rows.first().focus();
  await change(page, answer, {
    data: {
      nodes: answer.data.nodes.map((node) =>
        node.id === "dune"
          ? { ...node, last_heard: minutesAgo(0) }
          : { ...node, name: `${node.name} again` },
      ),
    },
  });
  await expect(rows).toHaveText([/Creek again/, /Dune/]);
  await page.keyboard.press("Tab");
  await expect(rows.nth(1)).toBeFocused();
  await expect(rows).toHaveText([/Creek again/, /Dune/]);

  // The answer to Message comes after the person opened another place.
  let release = (): void => {};
  const gate = new Promise<void>((done) => {
    release = done;
  });
  await page.route("**/api/v1/conversations", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    await gate;
    await route.fulfill({ json: { id: "late" } });
  });
  await rows.nth(1).click();
  await selectionPanel(page).getByRole("button", { name: "Message" }).click();
  await backLink(page).click();
  await openPlace(page, "Settings");
  await expect(page).toHaveURL(/\/settings/);
  const answered = page.waitForResponse("**/api/v1/conversations");
  release();
  await answered;
  await page.evaluate(() => new Promise((done) => setTimeout(done, 200)));
  await expect(page).toHaveURL(/\/settings/);
});

test("does not blame the radio while only the page has no updates", async ({
  page,
}) => {
  await serve(page, { nodes: [own] });
  await page.addInitScript(() =>
    Object.defineProperty(window, "EventSource", {
      value: class {
        onerror: (() => void) | null = null;
        constructor() {
          queueMicrotask(() => this.onerror?.());
        }
        addEventListener(): void {}
        close(): void {}
      },
    }),
  );
  await openMap(page);
  await expect(page.locator(".connection-notice")).toContainText(
    "Live updates stopped",
  );
  await expect(page.locator("#page-heading")).toHaveText(
    "Listening for radios",
  );
});

test("keeps the newest press when the map choices load late", async ({
  page,
}) => {
  await serve(page, {
    nodes: [
      radio("west", "West", [-83.4, 42]),
      radio("east", "East", [-82.6, 42]),
    ],
  });
  let first = 0;
  // The first press gives up after its last try. The second press still has one.
  await page.route(/\/assets\/MapChoices-[^/]+\.js$/, async (route) => {
    first ||= Date.now();
    if (Date.now() - first < 3_600) await route.abort("failed");
    else await route.continue();
  });
  await openMap(page);
  const middle = await clearCenter(page);
  const press = (y: number) =>
    page
      .locator(".renderer-canvas")
      .click({ button: "right", position: { x: middle.x, y: middle.y + y } });
  await press(200);
  await page.waitForTimeout(1_500);
  await press(150);
  await expect(
    page.getByRole("group", { name: "This place on the map" }),
  ).toBeVisible();
});

test("opens map choices by right-click and from the keyboard", async ({
  page,
}) => {
  await serve(page, {
    nodes: [
      radio("west", "West", [-83.4, 42]),
      radio("east", "East", [-82.6, 42]),
    ],
  });
  await openMap(page);
  const choices = page.getByRole("group", { name: "This place on the map" });
  const canvas = page.locator(".renderer-canvas canvas");
  const middle = await clearCenter(page);
  await page
    .locator(".renderer-canvas")
    .click({ button: "right", position: { x: middle.x, y: middle.y + 200 } });
  await expect(
    choices.getByRole("button", { name: "Center here" }),
  ).toBeFocused();
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(choices).toHaveCount(0);
  await expect(canvas).toBeFocused();

  await page.keyboard.press("Enter");
  await choices.getByRole("button", { name: "Center here" }).click();
  await expect(page.getByTestId("renderer-announcement")).toHaveText(
    "The map moved.",
  );
  await showAllRadios(page);
  await expect(choices).toHaveCount(0);

  // A press on the map closes the choices, and does not open them again.
  await page.keyboard.press("Enter");
  await expect(choices).toBeVisible();
  await page
    .locator(".renderer-canvas")
    .click({ position: { x: middle.x, y: middle.y + 200 } });
  await expect(choices).toHaveCount(0);

  // After a drag that closed the choices, the keyboard still opens them.
  await page.keyboard.press("Enter");
  await expect(choices).toBeVisible();
  await page.mouse.move(middle.x, middle.y + 200);
  await page.mouse.down();
  await page.mouse.move(middle.x + 60, middle.y + 160, { steps: 5 });
  await page.mouse.up();
  await expect(choices).toHaveCount(0);
  await canvas.focus();
  await page.keyboard.press("Enter");
  await expect(choices).toBeVisible();
});

test("clicking open map space clears a selection and stays on the current page", async ({
  page,
}) => {
  await serve(page, { nodes: [own, radio("barn", "Barn", [-83.05, 42])] });
  await page.goto("/map?selected_kind=node&selected=barn");
  await expect(selectionHeading(page)).toHaveText("Barn");
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-ready", "true");
  const canvas = page.locator(".renderer-canvas");
  const choices = page.getByRole("group", { name: "This place on the map" });
  const emptyPoint = async () => {
    const middle = await clearCenter(page);
    return { x: middle.x, y: middle.y + 200 };
  };
  await page.getByRole("button", { name: "Hide menu" }).click();
  await canvas.click({ position: await emptyPoint() });
  await expect(page).toHaveURL(/selected=barn/);
  await page.getByRole("button", { name: "Show menu" }).click();
  await expect(selectionHeading(page)).toHaveText("Barn");
  await canvas.click({ position: await emptyPoint() });
  await expect(selectionPanel(page)).toHaveCount(0);
  await expect(choices).toHaveCount(0);
  await canvas.click({ position: await emptyPoint() });
  await expect(choices).toHaveCount(0);
  await page.goto("/settings");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await canvas.click({ position: await emptyPoint() });
  await expect(page).toHaveURL(/\/settings$/);
  await expect(choices).toHaveCount(0);
});

/** Kilometers in the words of the map, which has one or two figures. */
function kilometers(words: string): number {
  if (words === "about half a mile") return KM_PER_MILE / 2;
  const found = /^about ([\d.,]+) (feet|foot|miles?)$/.exec(words);
  if (!found?.[1]) throw new Error(`Not a distance: ${words}`);
  const value = Number(found[1].replace(/,/g, ""));
  return found[2]?.startsWith("mile") ? value * KM_PER_MILE : value * 0.0003048;
}

const PAIRS = 16;

/** Pairs of radios, each farther apart than the pair before it. */
function pairs(size: number, latitude: number): [WorkspaceNode[], number[]] {
  const eastKm = KM_PER_DEGREE * Math.cos((latitude * Math.PI) / 180);
  const apart = Array.from(
    { length: PAIRS },
    (_, index) => size * 0.012 * 1.26 ** index,
  );
  const nodes = apart.flatMap((distance, index) => {
    const x = (index % 4) * size;
    const y = Math.floor(index / 4) * size * 0.8;
    const at = (shift: number): [number, number] => [
      -83 + (x + shift) / eastKm,
      latitude + y / KM_PER_DEGREE,
    ];
    return [
      radio(`${index}-a`, `Pair ${index} A`, at(-distance / 2)),
      radio(`${index}-b`, `Pair ${index} B`, at(distance / 2)),
    ];
  });
  return [nodes, apart];
}

for (const [size, latitude] of [
  [0.5, 42],
  [7, 42],
  [90, 42],
  [30, 61],
] as const)
  test(`groups the radios within the distance that it says, with pairs ${size} km apart at ${latitude} degrees`, async ({
    page,
  }) => {
    const [nodes, apart] = pairs(size, latitude);
    await serve(page, { nodes });
    await openMap(page);
    await groupButton(page).click();
    const slider = page.getByRole("slider", { name: "Group radios within" });
    const result = page.locator(".renderer-group .renderer-popover p");
    const counts = new Set<number>();
    for (const pixels of [28, 44, 60, 80]) {
      await slider.fill(String(pixels));
      await expect
        .poll(async () => {
          const said = kilometers(
            await page.locator(".renderer-group-label output").innerText(),
          );
          const groups = Number(
            /Makes (\d+) group/.exec(await result.innerText())?.[1] ?? 0,
          );
          counts.add(groups);
          const within = (limit: number) =>
            apart.filter((distance) => distance <= limit).length;
          // The words have one or two figures, and each pair stands alone.
          return groups >= within(said * 0.88) && groups <= within(said * 1.13);
        })
        .toBe(true);
    }
    expect(counts.size).toBeGreaterThan(2);

    // The circle has the same size as the distance on the scale of the map.
    const scale = page.locator(".maplibregl-ctrl-scale");
    const [, length = "", unit] =
      /^([\d.]+)\s*(ft|mi)$/.exec((await scale.innerText()).trim()) ?? [];
    const scaleBox = await scale.boundingBox();
    const ring = await page.locator(".renderer-ring").boundingBox();
    if (!scaleBox || !ring || !unit) throw new Error("No scale or circle");
    const kmPerPixel =
      (Number(length) * (unit === "mi" ? KM_PER_MILE : 0.0003048)) /
      (scaleBox.width - 2);
    const said = kilometers(
      await page.locator(".renderer-group-label output").innerText(),
    );
    expect((ring.width / 2) * kmPerPixel).toBeGreaterThan(said * 0.8);
    expect((ring.width / 2) * kmPerPixel).toBeLessThan(said * 1.2);
  });

test("keeps the chosen group size, and resets it", async ({ page }) => {
  await serve(page, { nodes: pairs(7, 42)[0] });
  await openMap(page);
  await groupButton(page).focus();
  await page.keyboard.press("Enter");
  const slider = page.getByRole("slider", { name: "Group radios within" });
  const distance = page.locator(".renderer-group-label output");
  const before = await distance.innerText();
  await slider.focus();
  for (let step = 0; step < 6; step += 1)
    await page.keyboard.press("ArrowRight");
  await expect(slider).toHaveValue("72");
  await expect(distance).not.toHaveText(before);
  await expect(slider).toHaveAttribute(
    "aria-valuetext",
    await distance.innerText(),
  );
  await expectAccessible(page);

  // Closer, the same size on the screen is a shorter distance.
  const wide = kilometers(await distance.innerText());
  await page.getByRole("button", { name: "Zoom in map", exact: true }).click();
  await expect
    .poll(async () => kilometers(await distance.innerText()) / wide)
    .toBeLessThan(0.6);

  await page.reload();
  await groupButton(page).click();
  await expect(slider).toHaveValue("72");
  await page.getByRole("button", { name: "Reset", exact: true }).click();
  await expect(slider).toHaveValue("48");
  await page.getByRole("button", { name: "Done", exact: true }).click();
  await expect(groupButton(page)).toBeFocused();
  await expect(slider).toBeHidden();
  expect(
    await page.evaluate(() => localStorage.getItem("bunnyui.grouping")),
  ).toBeNull();
});

test("names the radios of a group under the pointer, and only there", async ({
  page,
}) => {
  await serve(page, {
    nodes: [
      radio("west", "West", [-83.2, 42]),
      radio("east", "East", [-82.8, 42]),
      ...["Barn", "Creek", "Dune", "Mill", "Pond"].map((name) =>
        radio(name.toLowerCase(), name, [-83, 42]),
      ),
    ],
  });
  await openMap(page);
  const name = page.locator(".renderer-map-hover");
  const canvas = page.locator(".renderer-canvas");
  await expect(name).toHaveCount(0);
  const { x, y } = await clearCenter(page);
  // The map can still move into place, which takes the name away.
  await expect(async () => {
    await canvas.hover({ position: { x, y: y + 150 } });
    await canvas.hover({ position: { x, y } });
    await expect(name).toHaveText(/^\w+, \w+, \w+, and 2 more$/, {
      timeout: 500,
    });
  }).toPass({ timeout: 10_000 });
  await expect(name).toHaveAttribute("aria-hidden", "true");
  await canvas.hover({ position: { x, y: y + 150 } });
  await expect(name).toHaveCount(0);
});

test("takes radios apart that report the same place", async ({ page }) => {
  const same: [number, number] = [-83, 42];
  await serve(page, {
    nodes: [
      ...Array.from({ length: 27 }, (_, index) =>
        radio(`stack-${index}`, `Stack ${index}`, same),
      ),
      radio("watched", "Watched one", same, { watched: true }),
    ],
  });
  await openMap(page);
  await groupButton(page).click();
  const makes = page.locator(".renderer-group .renderer-popover .metadata");
  await expect(makes).toContainText(/Makes \d+ groups?\./);
  const zoomIn = page.getByRole("button", { name: "Zoom in map", exact: true });
  for (let step = 0; step < 4; step += 1) await zoomIn.click();
  await expect(makes).toContainText("Makes no groups here.");
});

for (const path of [
  "/messages",
  "/analysis",
  "/analysis/facts",
  "/packets",
  "/settings",
  "/settings/alerts",
  "/settings/alerts/new",
  "/settings/phone",
  "/settings/messages",
  "/settings/updates",
  "/settings/appearance",
  "/settings/account",
  "/settings/storage",
  "/settings/plugins",
  "/sources",
  "/sources/add",
  "/sources/settings/new-server",
  "/rules",
])
  test(`opens a radio from the map while ${path} is open`, async ({ page }) => {
    await serveOne(page);
    await page.goto(path);
    await expect(page.locator("#page-heading")).toBeVisible();
    await pressCenter(page);
    await expect(selectionHeading(page)).toHaveText("Barn");
    await expect(page).toHaveURL(/\/map\?.*selected=barn/);
    // The browser leads back to the page that was open.
    await page.goBack();
    await expect(page).toHaveURL(path);
    await expect(selectionPanel(page)).toHaveCount(0);
  });

test("opens a line from the map while Messages is open", async ({ page }) => {
  await serve(page, {
    nodes: [own, radio("barn", "Barn", [-83.05, 42])],
    links: [makeLink(1, { transmitter: "barn", receiver: "own" })],
  });
  await page.goto("/messages");
  await pressCenter(page);
  await expect(selectionHeading(page)).toHaveText(
    /Barn and Attic|Attic and Barn/,
  );
});

test("asks before a press on the map discards typed text", async ({ page }) => {
  await serveOne(page);
  await page.goto("/settings/account/password");
  const current = page.getByLabel("Current password", { exact: true });
  await current.fill("fictional words");
  await pressCenter(page);
  await expect(leaving(page)).toContainText(
    "What you have not saved here is lost.",
  );
  await expectAccessible(page);
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(leaving(page)).toBeHidden();
  await expect(current).toHaveValue("fictional words");

  await pressCenter(page);
  await leaving(page).getByRole("button", { name: "Open the radio" }).click();
  await expect(selectionHeading(page)).toHaveText("Barn");
  await expect(leaving(page)).toBeHidden();
  expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe(
    "BODY",
  );

  // Without text, nothing is lost and nothing is asked.
  await page.goto("/settings/account/password");
  await current.fill("fictional words");
  await current.fill("");
  await pressCenter(page);
  await expect(selectionHeading(page)).toHaveText("Barn");
});

test("follows a link of the application without loading the page again", async ({
  page,
}) => {
  await serve(page, { nodes: [radio("barn", "Barn", [-83, 42])] });
  await page.goto("/topology");
  await page.evaluate(() => {
    document.documentElement.dataset.sameDocument = "yes";
  });
  await page.getByRole("link", { name: "Open the map", exact: true }).click();
  await expect(page).toHaveURL(/\/map/);
  await expect(page.locator("html")).toHaveAttribute(
    "data-same-document",
    "yes",
  );
});

test("asks before Escape or a radio of the map discards typed coordinates", async ({
  page,
}) => {
  await serveOne(page);
  await page.goto("/map?selected_kind=node&selected=barn&selected_page=place");
  await page.getByLabel("Latitude", { exact: true }).fill("42.5");
  // Escape goes back as the link does, so it asks too.
  await backLink(page).focus();
  await page.keyboard.press("Escape");
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(leaving(page)).toBeHidden();
  await pressCenter(page);
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByLabel("Latitude", { exact: true })).toHaveValue(
    "42.5",
  );
});

test("asks before another radio gets its place while a typed key waits", async ({
  page,
}) => {
  await mockKey(page);
  await serve(page, {
    nodes: [
      { ...own, position: null },
      radio("west", "West", [-83.4, 42]),
      radio("east", "East", [-82.6, 42]),
    ],
  });
  await page.goto("/map?selected_kind=node&selected=west&selected_page=key");
  // The panel of the map keeps its own section, out of sight.
  await openDetails(
    page.locator("#main details.advanced", { hasText: "a key by hand" }),
  );
  const key = page.getByLabel("Enter a public key by hand", { exact: true });
  await key.fill("fictional");
  // The open radio stands in the middle, so press beside it.
  const { x, y } = await clearCenter(page);
  await page
    .locator(".renderer-canvas")
    .click({ button: "right", position: { x, y: y + 150 } });
  const place = page
    .getByRole("group", { name: "This place on the map" })
    .getByRole("button", { name: "Put Attic here" });
  await place.click();
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(key).toHaveValue("fictional");
  await expect(selectionHeading(page)).not.toHaveText("Place on the map");
});

test("asks before a press on the map discards a key that is shown once", async ({
  page,
}) => {
  await serveOne(page);
  await page.route("**/api/v1/auth/credentials", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    await route.fulfill({
      status: 201,
      json: {
        id: "key-1",
        name: "Fictional display",
        prefix: "fictional",
        scopes: ["observe:read"],
        created_at: minutesAgo(0),
        expires_at: null,
        revoked_at: null,
        last_used_at: null,
        token: "fictional-token",
      },
    });
  });
  await page.goto("/settings/access/new");
  await page.getByLabel("Name of the key").fill("Fictional display");
  await page
    .getByRole("button", { name: "Generate API key", exact: true })
    .click();
  const shown = page.getByLabel("Key for Fictional display");
  await expect(shown).toBeVisible();
  await pressCenter(page);
  await leaving(page).getByRole("button", { name: "Cancel" }).click();
  await expect(shown).toHaveValue("fictional-token");
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("an empty map tap collapses the sheet and preserves the radio or search", async ({
    page,
  }) => {
    await serveOne(page);
    await openMap(page);
    const canvas = page.locator(".renderer-canvas");
    const reopen = page.getByRole("button", { name: "Show menu" });
    const tapEmpty = async () => {
      const clear = await page.locator(".renderer-clear").boundingBox();
      if (!clear) throw new Error("The map must have an exposed area");
      await page.touchscreen.tap(
        clear.x + clear.width / 4,
        clear.y + clear.height / 2,
      );
    };
    await canvas.tap({ position: await clearCenter(page) });
    await expect(selectionHeading(page)).toHaveText("Barn");
    const selected = page.url();
    await tapEmpty();
    await expect(reopen).toBeVisible();
    await expect(page).toHaveURL(selected);
    await reopen.tap();
    await expect(selectionHeading(page)).toHaveText("Barn");
    await openDetails(selectionPanel(page).locator("details.advanced"));
    await page.locator("#radio-tool-details").tap();
    await expect(page.locator("#main")).toHaveClass(/app-panel-tall/);
    await page.goBack();
    await expect(selectionHeading(page)).toHaveText("Barn");
    await expect(page.locator("#main")).not.toHaveClass(/app-panel-tall/);
    await page.goForward();
    await expect(page.locator("#main")).toHaveClass(/app-panel-tall/);

    await page.goto("/nodes");
    const search = page.getByRole("searchbox", { name: "Find a radio" });
    await search.fill("Bar");
    await tapEmpty();
    await expect(reopen).toBeVisible();
    await reopen.tap();
    await expect(search).toHaveValue("Bar");
  });

  test("opens map choices with a touch and hold", async ({ page }) => {
    await serveOne(page);
    await openMap(page);
    const canvas = await page.locator(".renderer-canvas").boundingBox();
    if (!canvas) throw new Error("A visible map is required");
    const point = await clearCenter(page);
    const touch = { x: canvas.x + point.x, y: canvas.y + point.y };
    const browser = await page.context().newCDPSession(page);
    try {
      await browser.send("Input.dispatchTouchEvent", {
        type: "touchStart",
        touchPoints: [touch],
      });
      const choices = page.getByRole("group", {
        name: "This place on the map",
      });
      await expect(
        choices.getByRole("button", { name: "Center here" }),
      ).toBeVisible();
      await browser.send("Input.dispatchTouchEvent", {
        type: "touchEnd",
        touchPoints: [],
      });
      const all = choices.getByRole("button", { name: "Show all radios" });
      await expect(all).toBeVisible();
      await all.tap();
      await expect(choices).toBeHidden();
    } finally {
      await browser.detach();
    }
  });

  test("opens a radio with a touch while Messages is open", async ({
    page,
  }) => {
    await serveOne(page);
    await page.goto("/messages");
    await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
      "data-ready",
      "true",
    );
    await page
      .locator(".renderer-canvas")
      .tap({ position: await clearCenter(page) });
    await expect(selectionHeading(page)).toHaveText("Barn");
    await expect(selectionPanel(page)).toBeVisible();
  });
});

for (const width of [1440, 390])
  test(`puts the own radio where a person presses, and draws its lines (${width})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 844 });
    const lost = { ...own, position: null };
    const others = [
      radio("west", "West", [-83.4, 42]),
      radio("east", "East", [-82.6, 42]),
    ];
    const links = others.map((node, index) =>
      makeLink(index + 1, { transmitter: node.id, receiver: "own" }),
    );
    const answer = await serve(page, { nodes: [lost, ...others], links });
    const sent: { longitude: number; latitude: number }[] = [];
    await page.route("**/api/v1/nodes/own/position-override", async (route) => {
      sent.push(route.request().postDataJSON());
      await route.fulfill({ json: { status: "accepted" } });
    });
    await openMap(page);
    const surface = page.getByTestId("renderer-surface");
    await expect(surface).toHaveAttribute("data-visible-link-count", "0");
    await expect(page.locator("#main")).toContainText(
      "Attic is not on the map",
    );
    await expectAccessible(page);
    await expectReflow(page);
    await page
      .locator(".renderer-canvas")
      .click({ button: "right", position: await clearCenter(page) });
    const choices = page.getByRole("group", { name: "This place on the map" });
    await expectAccessible(page);
    await choices.getByRole("button", { name: "Put Attic here" }).click();
    await expect(selectionHeading(page)).toHaveText("Place on the map");
    await expect.poll(() => sent.length).toBe(1);
    const [place] = sent;
    if (!place) throw new Error("The place must be sent");
    expect(place.longitude).toBeGreaterThan(-83.4);
    expect(place.longitude).toBeLessThan(-82.6);

    const position = {
      ...place,
      origin: "operator_override" as const,
      observed_at: minutesAgo(0),
      freshness: "fresh" as const,
      precision_m: null,
    };
    await change(page, answer, {
      data: { nodes: [{ ...own, position }, ...others] },
    });
    await expect(selectionPanel(page)).toContainText("The radio is moved.");
    await expect(surface).toHaveAttribute("data-visible-link-count", "2");
    expect(sent).toHaveLength(1);
    // Two steps back lead to the list, which has nothing left to ask.
    await backLink(page).click();
    await backLink(page).click();
    await expect(page.locator("#main")).not.toContainText("not on the map");
  });

test("says what is wrong with each coordinate, and sends nothing", async ({
  page,
}) => {
  await serve(page, { nodes: [own, radio("barn", "Barn", [-83.05, 42])] });
  const sent: unknown[] = [];
  await page.route("**/position-override", async (route) => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ json: { status: "accepted" } });
  });
  await page.goto("/map?selected_kind=node&selected=barn&selected_page=place");
  const latitude = page.getByLabel("Latitude", { exact: true });
  const longitude = page.getByLabel("Longitude", { exact: true });
  const put = page.getByRole("button", { name: "Put it here", exact: true });
  await latitude.fill("89");
  await longitude.fill("");
  await put.click();
  await expect(latitude).toHaveAccessibleDescription(/The map ends there/);
  await expect(latitude).toBeFocused();
  await expect(longitude).toHaveAccessibleDescription(/from -180 to 180/);
  await expectAccessible(page);
  await latitude.fill("42.5");
  await longitude.fill("-83.5");
  await put.click();
  await expect.poll(() => sent).toEqual([{ latitude: 42.5, longitude: -83.5 }]);
});

test("still confirms a change that the server shows late", async ({ page }) => {
  const barn = radio("barn", "Barn", [-83.05, 42]);
  const answer = await serve(page, { nodes: [own, barn] });
  await page.route("**/position-override", (route) =>
    route.fulfill({ json: { status: "accepted" } }),
  );
  await page.goto("/map?selected_kind=node&selected=barn&selected_page=place");
  await page.getByLabel("Latitude", { exact: true }).fill("42.5");
  await page.getByRole("button", { name: "Put it here", exact: true }).click();
  const panel = selectionPanel(page);
  await expect(panel).toContainText("could not confirm the change yet", {
    timeout: 20_000,
  });
  const position = {
    latitude: 42.5,
    longitude: -83.05,
    origin: "operator_override" as const,
    observed_at: minutesAgo(0),
    freshness: "fresh" as const,
    precision_m: null,
  };
  await change(page, answer, {
    data: { nodes: [own, { ...barn, position }] },
  });
  await expect(panel).toContainText("The radio is moved.", { timeout: 35_000 });
});

test("moves another radio only from the page of its place", async ({
  page,
}) => {
  await serve(page, { nodes: [own, radio("barn", "Barn", [-83.05, 42])] });
  await openMap(page);
  const choices = page.getByRole("group", { name: "This place on the map" });
  const canvas = page.locator(".renderer-canvas canvas");
  await canvas.press("Enter");
  await expect(choices.getByRole("button")).toHaveText([
    "Center here",
    "Show all radios",
  ]);
  await page.goto("/map?selected_kind=node&selected=barn&selected_page=place");
  await expect(selectionHeading(page)).toHaveText("Place on the map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  await canvas.press("Enter");
  await expect(
    choices.getByRole("button", { name: "Put Barn here" }),
  ).toBeFocused();
});
