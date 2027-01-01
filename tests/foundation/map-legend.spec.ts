import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type {
  WorkspaceLink,
  WorkspaceNode,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { captureReference, expectAccessible } from "./page-checks";
import { change, minutesAgo, openMap, own, radio, serve } from "./radio-mesh";
import {
  backLink,
  legendButton,
  lineSwitch,
  openLegend,
  radioRow,
  selectionHeading,
  selectionPanel,
} from "./workspace-controls";
import { makeLink } from "./workspace-data";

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

const surface = (page: Page) => page.getByTestId("renderer-surface");
const popover = (page: Page) =>
  page
    .locator(".renderer-controls > details")
    .filter({ has: legendButton(page) })
    .locator(".renderer-popover");
const key = (page: Page) => popover(page).locator(".legend-key > li");
const all = (page: Page) => lineSwitch(page, "All known connections");
const announcement = (page: Page) => page.getByTestId("renderer-announcement");
const storedChoice = (page: Page) =>
  page.evaluate(() => localStorage.getItem("bunnyui.lines"));
const lines = (page: Page, count: number) =>
  expect(surface(page)).toHaveAttribute(
    "data-visible-link-count",
    String(count),
  );

/** Strangers in a row, each joined to the next one. */
function row(count: number): {
  nodes: WorkspaceNode[];
  links: WorkspaceLink[];
} {
  const nodes = Array.from({ length: count }, (_, index) =>
    radio(`far-${index}`, `Station ${index}`, [
      -82.9 + (index % 6) * 0.05,
      42.05 + Math.floor(index / 6) * 0.05,
    ]),
  );
  return {
    nodes,
    links: nodes
      .slice(1)
      .map(({ id }, index) =>
        makeLink(index + 10, { transmitter: `far-${index}`, receiver: id }),
      ),
  };
}

const barn = radio("barn", "Barn", [-83.05, 42]);
const toBarn = makeLink(1, { transmitter: "own", receiver: "barn" });
const overMqtt = makeLink(2, {
  transmitter: "own",
  receiver: "far-0",
  evidence: "traceroute_mqtt",
  snr_db: null,
  known_signal_samples: 0,
});

/** Two lines of the own radio and 29 of others, so not all are shown at first. */
function large() {
  const { nodes, links } = row(30);
  return { nodes: [own, barn, ...nodes], links: [toBarn, overMqtt, ...links] };
}

test("explains the lines of the map, and keeps the choice to show all of them", async ({
  page,
}) => {
  const mesh = await serve(page, large());
  await openMap(page);
  await lines(page, 2);

  const button = legendButton(page);
  await expect(button).toHaveAccessibleName("Map legend");
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(
    popover(page).getByRole("heading", { name: "What the lines mean" }),
  ).toBeVisible();
  await expect(key(page)).toHaveText([
    "Your radios",
    "A radio you open",
    "Other radios",
    "Over MQTT",
    "Traceroute in progress",
  ]);
  await expect(popover(page).locator(".line-sample")).toHaveCount(5);
  await expect(all(page)).not.toBeChecked();
  await expect(all(page)).toHaveAccessibleDescription(
    "Off shows your radios, the one you open, and reports you asked for. Until you choose, a map of up to 25 lines shows all.",
  );
  await expect(popover(page)).toContainText("Drawing 2 of 31 lines.");
  await expect(announcement(page)).toBeEmpty();
  await expectAccessible(page);

  await page.keyboard.press("Tab");
  await expect(all(page)).toBeFocused();
  await page.keyboard.press("Space");
  await lines(page, 31);
  await expect(announcement(page)).toHaveText("Drawing 31 of 31 lines.");
  expect(await storedChoice(page)).toBe("all");
  await expect(page).not.toHaveURL(/lines/);

  // New data changes the sentence, and only a choice is announced.
  await change(page, mesh, {
    data: { links: [toBarn, ...mesh.data.links.slice(2)] },
  });
  await expect(popover(page)).toContainText("Drawing 30 of 30 lines.");
  await expect(announcement(page)).toHaveText("Drawing 31 of 31 lines.");

  await page.keyboard.press("Escape");
  await expect(popover(page)).toHaveCount(0);
  await expect(button).toBeFocused();

  await page.reload();
  await lines(page, 30);
  await openLegend(page);
  await expect(all(page)).toBeChecked();
  await popover(page).getByRole("button", { name: "Reset" }).click();
  await lines(page, 1);
  await expect(all(page)).not.toBeChecked();
  expect(await storedChoice(page)).toBeNull();
  await popover(page).getByRole("button", { name: "Done" }).click();
  await expect(popover(page)).toHaveCount(0);
  await expect(button).toBeFocused();
});

test("moves the map to the own radios, and offers it only with a position", async ({
  page,
}) => {
  const mesh = await serve(page, large());
  await openMap(page);
  const label = page.locator('.renderer-map-label[data-node-id="own"]');
  await expect(label).toBeVisible();
  await openLegend(page);
  const center = popover(page).getByRole("button", {
    name: "Center on my radios",
  });
  await center.click();
  await expect(announcement(page)).toHaveText("The map shows your radios.");
  await expect(popover(page)).toHaveCount(0);
  await expect(legendButton(page)).toBeFocused();
  // The radio stands in the middle of the part that the panel leaves clear.
  const middle = async (target: Locator): Promise<[number, number]> => {
    const box = await target.boundingBox();
    if (!box) throw new Error("It must be visible");
    return [box.x + box.width / 2, box.y + box.height / 2];
  };
  const [x, y] = await middle(page.locator(".renderer-clear"));
  await expect
    .poll(async () => Math.abs((await middle(label))[0] - x))
    .toBeLessThan(4);
  // Its name stands above or below the radio.
  expect(Math.abs((await middle(label))[1] - y)).toBeLessThan(60);

  await change(page, mesh, {
    data: {
      nodes: mesh.data.nodes.map((node) =>
        node.id === "own" ? { ...node, position: null } : node,
      ),
    },
  });
  await openLegend(page);
  await expect(center).toHaveCount(0);
});

test("shows the lines of a radio that is opened, and keeps them while one of its lines is open", async ({
  page,
}) => {
  await serve(page, large());
  await openMap(page);
  await lines(page, 2);
  await page.goto("/map?selected_kind=node&selected=far-10");
  await expect(selectionHeading(page)).toHaveText("Station 10");
  await lines(page, 4);

  // A line of the opened radio leads to its page, and the other line stays.
  await expect(async () => {
    const [from, to] = await Promise.all(
      ["far-10", "far-11"].map((id) =>
        page.locator(`.renderer-map-label[data-node-id="${id}"]`).boundingBox(),
      ),
    );
    if (!from || !to) throw new Error("Both names must be visible");
    // A name stands just below its radio.
    await page.mouse.click(
      (from.x + from.width / 2 + to.x + to.width / 2) / 2,
      (from.y + to.y) / 2 - 13,
    );
    await expect(page).toHaveURL(/selected_kind=link/, { timeout: 1_000 });
  }).toPass();
  await expect(selectionHeading(page)).toHaveText("Station 10 and Station 11");
  await lines(page, 4);
  await captureReference(page, "map-legend", "opened-line", false);

  await backLink(page).click();
  await expect(selectionPanel(page)).toHaveCount(0);
  await lines(page, 2);

  // From an address, no radio is open behind the line.
  await page.goto("/map?selected_kind=link&selected=link-20");
  await expect(selectionHeading(page)).toHaveText("Station 10 and Station 11");
  await lines(page, 3);
});

test("keeps every line of the opened radio in a very large mesh, also over the list of another radio", async ({
  page,
}) => {
  const answer = await serve(page, { nodes: [own, barn], links: [toBarn] });
  answer.data.bounds = {
    ...answer.data.bounds,
    links_truncated: true,
    total_links: 12_000,
  };
  // Only the answer about the own radio has its other two lines.
  const ends = [
    radio("creek", "Creek", [-83.02, 42.01]),
    radio("dune", "Dune", [-82.98, 42.02]),
  ];
  await page.route("**/api/v1/workspace?**node=own**", (route) =>
    route.fulfill({
      json: {
        ...answer.data,
        nodes: [own, barn, ...ends],
        links: [
          toBarn,
          ...ends.map(({ id }, index) =>
            makeLink(index + 3, { transmitter: "own", receiver: id }),
          ),
        ],
      },
    }),
  );
  await page.goto("/links");
  const choice = page.getByLabel("Show links of", { exact: true });
  await choice.fill("Barn");
  await choice.press("ArrowDown");
  await choice.press("Enter");
  await lines(page, 1);
  await page
    .getByRole("button", { name: /Attic and Barn|Barn and Attic/ })
    .click();
  await selectionPanel(page).getByRole("button", { name: "Attic" }).click();
  await expect(selectionHeading(page)).toHaveText("Attic");
  await lines(page, 3);
  await page.goBack();
  await expect(selectionHeading(page)).toHaveText(/Barn/);
  // The count would change only with the next drawing.
  await page.evaluate(() => new Promise((done) => setTimeout(done, 500)));
  await lines(page, 3);
});

test("hides the lines of other radios in a small mesh, and says what to do without an own one", async ({
  page,
}) => {
  await serve(page, row(4));
  await openMap(page);
  await lines(page, 3);
  await openLegend(page);
  await expect(key(page)).toHaveText([
    "A radio you open",
    "Other radios",
    "Over MQTT",
    "Traceroute in progress",
  ]);
  // Two dots for each kind of radio, and none for a radio of their own.
  await expect(key(page).nth(2).locator("path")).toHaveCount(2);
  await expect(all(page)).toBeChecked();
  await expect(all(page)).toHaveAccessibleDescription(
    /^Off shows the radio you open and reports you asked for\./,
  );
  await all(page).uncheck();
  await lines(page, 0);
  const nothing =
    "No lines yet. Open a radio, or turn on All known connections.";
  await expect(popover(page)).toContainText(nothing);
  await expect(announcement(page)).toHaveText(nothing);
  expect(await storedChoice(page)).toBe("own");

  await page.keyboard.press("Escape");
  await radioRow(page, /Station 1/).click();
  await lines(page, 2);
  await openLegend(page);
  await lineSwitch(page, "Radio lines").uncheck();
  await lines(page, 0);
  await expect(popover(page)).toContainText(
    "No lines are showing. Radios stay on the map.",
  );
});

test("says that a mesh without connections has none to draw", async ({
  page,
}) => {
  await serve(page, { nodes: [own, barn], links: [] });
  await openMap(page);
  await openLegend(page);
  await expect(popover(page)).toContainText(
    "There are no connections to draw.",
  );
});

// A shorter window has no room for the map above the details, so the menu rests there.
for (const size of [
  { width: 320, height: 560 },
  { width: 640, height: 560 },
  { width: 390, height: 844 },
])
  test(`keeps what the Tools menu opens on the screen at ${size.width} by ${size.height}`, async ({
    page,
  }) => {
    const inside = async (item: Locator) => {
      await expect(item).toBeVisible();
      await expect
        .poll(async () => {
          const box = await item.boundingBox();
          return (
            box !== null &&
            box.x >= 0 &&
            box.y >= 0 &&
            box.x + box.width <= size.width &&
            box.y + box.height <= size.height
          );
        })
        .toBe(true);
    };
    await page.setViewportSize(size);
    await serve(page, large());
    await page.goto("/map?selected_kind=node&selected=far-10");
    await expect(selectionHeading(page)).toHaveText("Station 10");
    await page.getByLabel("Map tools", { exact: true }).click();
    await openLegend(page);
    await inside(popover(page));
    const done = popover(page).getByRole("button", { name: "Done" });
    await done.scrollIntoViewIfNeeded();
    await inside(done);
    await done.click();
    await expect(popover(page)).toHaveCount(0);

    await page.goto("/topology?selected_kind=node&selected=far-10");
    await expect(surface(page)).toHaveAttribute("data-ready", "true");
    await page.getByLabel("Graph tools", { exact: true }).click();
    await page.getByLabel("Move the graph", { exact: true }).click();
    await inside(page.locator(".renderer-pan"));
  });

test("explains the lines of the graph without the parts that only a map has", async ({
  page,
}) => {
  await serve(page, large());
  await page.goto("/topology");
  await expect(surface(page)).toHaveAttribute("data-ready", "true");
  await lines(page, 30);
  await expect(legendButton(page)).toHaveAccessibleName("Graph legend");
  await openLegend(page);
  await expect(key(page)).toHaveText([
    "Your radios",
    "A radio you open",
    "Other radios",
  ]);
  // A broken line in the graph says how a line is known, and not whose it is.
  for (const path of await key(page).locator("path").all())
    await expect(path).toHaveCSS("stroke-dasharray", "none");
  await expect(popover(page)).toContainText(
    "Broken lines are neighbor reports, route hops, or guesses.",
  );
  await expect(all(page)).toBeChecked();
  await expect(all(page)).toHaveAccessibleDescription(
    /a graph of up to 500 lines shows all\.$/,
  );
  await expect(lineSwitch(page, "Radio lines")).toHaveCount(0);
  await expect(lineSwitch(page, "MQTT lines")).toHaveCount(0);
  await captureReference(page, "map-legend", "graph", false);
  // Both open at the same place, so only one is open at a time.
  await page.getByLabel("Move the graph", { exact: true }).click();
  await expect(page.locator(".renderer-pan")).toBeVisible();
  await expect(popover(page)).toHaveCount(0);
  await openLegend(page);
  await expect(page.locator(".renderer-pan")).toBeHidden();
  await all(page).uncheck();
  await lines(page, 1);
  await expectAccessible(page);
});

for (const size of [
  { width: 320, height: 400 },
  { width: 320, height: 568 },
  { width: 390, height: 844 },
  { width: 844, height: 390 },
  { width: 1440, height: 900 },
])
  test(`keeps the whole legend within reach at ${size.width} by ${size.height}`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await serve(page, large());
    await openMap(page);
    await openLegend(page);
    const box = await popover(page).boundingBox();
    if (!box) throw new Error("The legend must be visible");
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(size.width);
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
    // It opens with the key in view, and the rest can be scrolled to.
    await expect(key(page).first()).toBeInViewport({ ratio: 1 });
    await captureReference(
      page,
      "map-legend",
      `${size.width}x${size.height}`,
      false,
    );
    for (const part of [
      all(page),
      lineSwitch(page, "MQTT lines"),
      popover(page).getByRole("button", { name: "Done" }),
    ]) {
      await part.focus();
      await expect(part).toBeInViewport({ ratio: 0.95 });
    }
    await expectAccessible(page);
  });

test("follows the theme and system colors", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await serve(page, large());
  await openMap(page);
  await openLegend(page);
  const strokes = () =>
    key(page).evaluateAll((items) =>
      items.map((item) =>
        [...item.querySelectorAll("g > path:first-child")].map(
          (path) => getComputedStyle(path).stroke,
        ),
      ),
    );
  const light = await strokes();
  const [mine, opened, other, dots, trace] = light;
  // The dots have the color of each owner, and every color is another one.
  expect(dots).toEqual([mine, opened, other].flat());
  expect(new Set([...(dots ?? []), ...(trace ?? [])]).size).toBe(4);
  await expectAccessible(page);

  await page.emulateMedia({ colorScheme: "dark" });
  await expect.poll(strokes).not.toEqual(light);
  await captureReference(page, "map-legend", "dark", false);
  await expectAccessible(page);

  await page.emulateMedia({ forcedColors: "active" });
  await expect.poll(async () => new Set((await strokes()).flat()).size).toBe(1);
  // Only the pattern tells them apart now.
  const patterns = await key(page).evaluateAll((items) =>
    items
      .slice(0, 4)
      .map((item) =>
        item.querySelector("path")?.getAttribute("stroke-dasharray"),
      ),
  );
  expect(new Set(patterns).size).toBe(4);
});

test("shows every reported connection, and offers no choice there", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("bunnyui.traffic", "mqtt");
  });
  const { nodes } = row(3);
  await serve(page, {
    nodes: [own, ...nodes],
    links: [1, 2].map((index) =>
      makeLink(index, {
        transmitter: `far-${index}`,
        receiver: "far-0",
        reporter: "far-0",
        evidence: "reported_neighbor",
        observed_at: minutesAgo(5),
      }),
    ),
  });
  await openMap(page);
  await lines(page, 0);
  await page.goto(
    "/map?selected_kind=node&selected=far-0&selected_page=connections",
  );
  await expect(selectionHeading(page)).toHaveText("Reported connections");
  await lines(page, 2);
  await openLegend(page);
  for (const name of [
    "All known connections",
    "Radio lines",
    "MQTT lines",
  ] as const)
    await expect(lineSwitch(page, name)).toBeDisabled();
  await expect(lineSwitch(page, "Radio lines")).toBeChecked();
  await expect(popover(page)).toContainText(
    "Showing only the connections this radio reported.",
  );
  await expectAccessible(page);
  expect(await storedChoice(page)).toBeNull();
  expect(
    await page.evaluate(() => localStorage.getItem("bunnyui.traffic")),
  ).toBe("mqtt");
});

test("offers to load the legend again after a failure", async ({ page }) => {
  let fail = true;
  let requests = 0;
  await page.route(/\/assets\/MapLegend-[^/]+\.js$/, async (route) => {
    requests += 1;
    if (fail) await route.abort("failed");
    else await route.continue();
  });
  await serve(page, large());
  await openMap(page);
  expect(requests).toBe(0);
  await legendButton(page).click();
  await expect(popover(page).getByRole("alert")).toHaveText(
    "Check the connection, and try again.",
  );
  await expect(popover(page)).toContainText("Map legend could not load");
  await expectAccessible(page);
  fail = false;
  await popover(page).getByRole("button", { name: "Try again" }).click();
  await expect(key(page)).toHaveCount(5);
  await page.keyboard.press("Escape");
  await expect(legendButton(page)).toBeFocused();
});
