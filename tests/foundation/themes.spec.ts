import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type { Workspace } from "../../contracts/foundation-client/types.gen";
import { POSITRON_STYLE } from "./browser-basemap";
import { mockCommands, mockKey, recorded } from "./commands-mock";
import { signInFixture } from "./fixture-auth";
import { CHANNEL, MessageService } from "./messages-mock";
import {
  expectAccessible,
  expectNoViolations,
  expectReflow,
  expectSimple,
  expectTidy,
  settled,
} from "./page-checks";
import { node, PublicationMock, published } from "./publications-mock";
import { item as attentionItem } from "./rules-mock";
import {
  canvasColors,
  observeDrawing,
  routePositron,
  sampleCanvas,
} from "./theme-rendering";
import {
  openDetails,
  openSettings,
  panControls,
  radioRow,
  selectionPanel,
} from "./workspace-controls";

type Theme = "light" | "dark";
type Appearance = "Light" | "Dark" | "Match this device";

const root = (page: Page) => page.locator("html");
const renderer = (page: Page) => page.getByTestId("renderer-surface");
const ridge = (page: Page) => radioRow(page, /Fixture Ridge/);
const option = (page: Page, name: string) =>
  page
    // The units have the same first choice as the colors.
    .getByRole("group", { name: /^(Colors|Map)$/ })
    .getByRole("radio", { name, exact: true });
const STREETS = "Streets and place names";
const GRID = "No map, only a grid";
const selectedColor = "selection-indicator";
// The selection ring of the graph is too thin for a pixel of its exact color.
const graphMarkerColor = "marker-fresh";
const fixtureMesh = "?network=fixture-meshtastic";

async function logIn(page: Page, request: APIRequestContext) {
  await page.context().addCookies((await signInFixture(request)).cookies);
}

async function choose(page: Page, name: Appearance): Promise<void> {
  await openSettings(page, "Appearance");
  await option(page, name).check();
}

async function ready(page: Page, mode: "map" | "topology") {
  const surface = renderer(page);
  await expect(surface).toHaveAttribute("data-renderer", mode);
  await expect(surface).toHaveAttribute("data-webgl2", "true");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await expect(surface).toHaveAttribute("data-rendered-revision", /^[1-9]\d*$/);
}

test("sets the device theme before the application module and follows device changes", async ({
  page,
}) => {
  const signIn = page.getByRole("heading", { name: "Sign in to BunnyUI" });
  const modules = /\/assets\/(?!theme\.js$)[^/]+\.js$/;
  let blocked = 0;
  await page.emulateMedia({ colorScheme: "light" });
  await page.route(modules, async (route) => {
    blocked += 1;
    await route.abort();
  });
  await page.goto("/nodes");
  expect(blocked).toBeGreaterThan(0);
  await expect(signIn).toHaveCount(0);
  await expect(root(page)).toHaveAttribute("data-theme", "light");
  await expect(root(page)).toHaveCSS("color-scheme", "light");
  expect(
    await page.evaluate(() => localStorage.getItem("bunnyui.theme")),
  ).toBeNull();

  await page.unroute(modules);
  await page.reload();
  await expect(signIn).toBeVisible();
  await expect(root(page)).toHaveAttribute("data-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(root(page)).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root(page)).toHaveAttribute("data-theme", "light");
});

for (const [stored, device] of [
  ["dark", "light"],
  ["light", "dark"],
] as const)
  test(`paints a stored ${stored} theme from the first frame on a ${device} device`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme: device });
    await page.addInitScript((theme) => {
      localStorage.setItem("bunnyui.theme", theme);
      const frames: string[] = [];
      Object.assign(window, { themeFrames: frames });
      // Nothing is painted before the page has a body.
      const look = (): void => {
        if (document.body) {
          const { colorScheme } = getComputedStyle(document.documentElement);
          const { backgroundColor } = getComputedStyle(document.body);
          frames.push(
            `${document.documentElement.dataset.theme} ${colorScheme} ${backgroundColor}`,
          );
        }
        requestAnimationFrame(look);
      };
      requestAnimationFrame(look);
    }, stored);
    await page.goto("/nodes");
    await expect(
      page.getByRole("heading", { name: "Sign in to BunnyUI" }),
    ).toBeVisible();
    const frames = await page.evaluate(
      () => (window as unknown as { themeFrames: string[] }).themeFrames,
    );
    expect(frames.length).toBeGreaterThan(1);
    expect([...new Set(frames)]).toEqual([
      expect.stringMatching(new RegExp(`^${stored} ${stored} rgb`)),
    ]);
  });

test("puts capitals in the middle of a line of text", async ({
  page,
  request,
}) => {
  await logIn(page, request);
  await page.goto("/settings");
  await expect(page.locator("#page-heading")).toBeVisible();
  // The line box places the middle of these two at the middle of a button or a row.
  const offset = await page.evaluate(async () => {
    const font = '400 100px "Overpass Variable"';
    await document.fonts.load(font);
    const context = document.createElement("canvas").getContext("2d");
    if (!context) throw new Error("The canvas must draw");
    context.font = font;
    const text = context.measureText("H");
    const line = (text.fontBoundingBoxAscent - text.fontBoundingBoxDescent) / 2;
    return Math.abs(line - text.actualBoundingBoxAscent / 2);
  });
  // In hundredths of the text size.
  expect(offset).toBeLessThan(1);
});

test("gives a dot and separate accents their own room in a line", async ({
  page,
  request,
}) => {
  await logIn(page, request);
  await page.goto("/settings");
  await expect(page.locator("#page-heading")).toBeVisible();
  const narrow = await page.evaluate(async () => {
    const family = getComputedStyle(document.body).fontFamily;
    await document.fonts.load(`400 100px ${family}`);
    const context = document.createElement("canvas").getContext("2d");
    if (!context) throw new Error("The canvas must draw");
    context.font = `400 100px ${family}`;
    return [..."\u00b7`\u00a8\u00af\u00b4\u00b8\u02c6\u02da\u02dc"].filter(
      (character) => context.measureText(character).width < 10,
    );
  });
  expect(narrow).toEqual([]);
});

test("keeps typed text and the focus when the theme changes", async ({
  page,
  request,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await logIn(page, request);
  await page.goto(selected("place"));
  const latitude = page.getByLabel("Latitude", { exact: true });
  await latitude.fill("12.34567");
  for (const colorScheme of ["dark", "light"] as const) {
    await page.emulateMedia({ colorScheme });
    await expect(root(page)).toHaveAttribute("data-theme", colorScheme);
    await expect(latitude).toHaveValue("12.34567");
    await expect(latitude).toBeFocused();
  }
});

test("applies the chosen appearance and keeps it through reload and sign-out", async ({
  page,
  request,
}) => {
  const signIn = page.getByRole("heading", { name: "Sign in to BunnyUI" });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/nodes");
  await expect(signIn).toBeVisible();
  await expect(root(page)).toHaveCSS("color-scheme", "dark");

  await logIn(page, request);
  await page.reload();
  await choose(page, "Light");
  await expect(root(page)).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(root(page)).toHaveCSS("color-scheme", "light");
  await expect(option(page, "Light")).toBeChecked();

  await page.setViewportSize({ width: 390, height: 780 });
  await choose(page, "Match this device");
  await expect(root(page)).toHaveCSS("color-scheme", "dark");
  expect(
    await page.evaluate(() => localStorage.getItem("bunnyui.theme")),
  ).toBeNull();
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root(page)).toHaveCSS("color-scheme", "light");
  await choose(page, "Dark");
  await expect(root(page)).toHaveCSS("color-scheme", "dark");
  await openSettings(page, "Account");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(signIn).toBeVisible();
  await expect(root(page)).toHaveAttribute("data-theme", "dark");
  await expect(root(page)).toHaveCSS("color-scheme", "dark");
});

test("synchronizes the chosen appearance across tabs", async ({
  page,
  request,
}) => {
  await logIn(page, request);
  const second = await page.context().newPage();
  try {
    await page.emulateMedia({ colorScheme: "dark" });
    await second.emulateMedia({ colorScheme: "dark" });
    await Promise.all([page.goto("/nodes"), second.goto("/nodes")]);
    await expect(root(second)).toHaveAttribute("data-theme", "dark");
    await openSettings(second, "Appearance");
    await expect(option(second, "Match this device")).toBeChecked();
    await choose(page, "Light");
    await expect(root(second)).toHaveCSS("color-scheme", "light");
    await expect(option(second, "Light")).toBeChecked();
    await choose(page, "Match this device");
    await expect(root(second)).toHaveCSS("color-scheme", "dark");
    await expect(option(second, "Match this device")).toBeChecked();
  } finally {
    await second.close();
  }
});

test("lets system forced colors override a chosen appearance", async ({
  page,
  request,
}) => {
  await logIn(page, request);
  await page.emulateMedia({ colorScheme: "light", forcedColors: "none" });
  await page.goto("/nodes");
  await choose(page, "Dark");
  const readColors = () =>
    root(page).evaluate((element) => {
      const color = (target: Element) => {
        const style = getComputedStyle(target);
        return { text: style.color, background: style.backgroundColor };
      };
      const probe = document.createElement("span");
      probe.style.color = "CanvasText";
      probe.style.backgroundColor = "Canvas";
      document.body.append(probe);
      const system = color(probe);
      probe.remove();
      return { actual: color(element), system };
    });
  const chosen = (await readColors()).actual;
  await page.emulateMedia({ forcedColors: "active" });
  await expect(root(page)).toHaveAttribute("data-theme", "dark");
  await expect
    .poll(async () => {
      const { actual, system } = await readColors();
      return (
        actual.text === system.text && actual.background === system.background
      );
    })
    .toBe(true);
  expect((await readColors()).actual).not.toEqual(chosen);
  await page.emulateMedia({ forcedColors: "none" });
  await expect.poll(async () => (await readColors()).actual).toEqual(chosen);
});

async function expectKeptView(
  page: Page,
  mode: "map" | "topology",
  roles: readonly string[],
) {
  const marker = mode === "map" ? selectedColor : graphMarkerColor;
  await ready(page, mode);
  await expect(selectionPanel(page)).toContainText("Fixture Ridge");
  // New data also draws again. Only the colors change here, so it stays away.
  await page.route(/\/api\/v1\/(attention|workspace)(\?|$)/, () => {});
  const selectedAtStart = (await canvasColors(page, roles))[marker];
  if (!selectedAtStart) throw new Error("Selected marker is missing");
  if (mode === "map") {
    await page.locator(".renderer-canvas canvas").focus();
    await page.keyboard.press("ArrowRight");
  } else {
    await openDetails(panControls(page));
    await page
      .getByRole("button", { name: "Pan graph down", exact: true })
      .click();
  }
  await expect
    .poll(async () => {
      const point = (await sampleCanvas(page, [marker]))[marker];
      return point?.count
        ? Math.hypot(point.x - selectedAtStart.x, point.y - selectedAtStart.y)
        : 0;
    })
    .toBeGreaterThan(20);
  const panned = (await canvasColors(page, roles))[marker];
  if (!panned) throw new Error("Panned marker is missing");
  const surface = renderer(page);
  const revision = await surface.getAttribute("data-rendered-revision");
  const scale =
    mode === "map"
      ? await page.locator(".maplibregl-ctrl-scale").textContent()
      : null;
  const layoutRequests = await page.evaluate(() => window.themeLayoutRequests);
  if (mode === "topology") expect(layoutRequests).toBeGreaterThan(0);

  // The device changes its colors, so the selection stays open.
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root(page)).toHaveAttribute("data-theme", "light");
  const recolored = (await canvasColors(page, roles))[marker];
  if (!recolored) throw new Error("Recolored marker is missing");
  expect(Math.abs(recolored.x - panned.x)).toBeLessThan(2);
  expect(Math.abs(recolored.y - panned.y)).toBeLessThan(2);
  if (scale)
    await expect(page.locator(".maplibregl-ctrl-scale")).toHaveText(scale);
  await expect(surface).toHaveAttribute(
    "data-rendered-revision",
    revision ?? "",
  );
  await expect(page).toHaveURL(/[?&]selected=fixture-ridge(?:&|$)/);
  await expect(selectionPanel(page)).toContainText("Fixture Ridge");
  expect(await page.evaluate(() => window.themeLayoutRequests)).toBe(
    layoutRequests,
  );
}

for (const online of [true, false]) {
  test(`recolors the ${online ? "Positron" : "offline"} map in place`, async ({
    page,
    request,
  }) => {
    await observeDrawing(page);
    await page.emulateMedia({ colorScheme: "dark" });
    const requests = await routePositron(page, online);
    await logIn(page, request);
    if (online) {
      await page.goto("/settings/appearance");
      await option(page, STREETS).check();
    }
    await page.goto(`/map${fixtureMesh}`);
    await ready(page, "map");
    await expect(page.getByTestId("renderer-status")).toContainText(
      online ? "The map background is shown." : "The map has no background",
    );
    await ridge(page).click();
    await expectKeptView(
      page,
      "map",
      online
        ? ["map-land", "map-water", "map-road", "map-place", selectedColor]
        : ["map-land", selectedColor],
    );
    expect(
      requests.filter((address) => address === POSITRON_STYLE),
    ).toHaveLength(online ? 1 : 0);
    if (!online) expect(requests).toEqual([]);
  });
}

test("recolors topology in place without requesting a layout", async ({
  page,
  request,
}) => {
  await observeDrawing(page);
  await page.emulateMedia({ colorScheme: "dark" });
  await logIn(page, request);
  await page.goto(`/topology${fixtureMesh}`);
  await ridge(page).click();
  await expectKeptView(page, "topology", [graphMarkerColor]);
});

test.describe("empty browser storage", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test("requests Positron by default and keeps the grid after reload", async ({
    page,
    request,
  }) => {
    const requests = await routePositron(page);
    await logIn(page, request);
    await page.goto(`/map${fixtureMesh}`);
    await ready(page, "map");
    await expect(page.getByTestId("renderer-status")).toContainText(
      "The map background is shown.",
    );
    expect(requests).toEqual([POSITRON_STYLE]);
    expect(
      await page.evaluate(() => localStorage.getItem("bunnyui.basemap")),
    ).toBeNull();
    await openSettings(page, "Appearance");
    await expect(option(page, STREETS)).toBeChecked();
    await option(page, GRID).check();
    await expect(page.getByTestId("renderer-status")).toContainText(
      "The map has no background",
    );
    await page.reload();
    await ready(page, "map");
    await expect(option(page, GRID)).toBeChecked();
    await expect(page.getByTestId("renderer-status")).toContainText(
      "The map has no background",
    );
    expect(requests).toEqual([POSITRON_STYLE]);
  });
});

const selected = (page = "") =>
  `/map${fixtureMesh}&selected_kind=node&selected=fixture-ridge${page && `&selected_page=${page}`}`;
const screens = [
  ["Map", `/map${fixtureMesh}`],
  ["One radio", selected()],
  ["Place on the map", selected("place")],
  ["Previous IDs", selected("ids")],
  ["Details", selected("details")],
  ["Topology", `/topology${fixtureMesh}`],
  ["Traffic", `/traffic${fixtureMesh}`],
  ["Nodes", `/nodes${fixtureMesh}`],
  ["Rules", "/rules"],
  ["Messages", "/messages"],
  ["Links", `/links${fixtureMesh}`],
  ["Ask", "/analysis"],
  ["Settings", "/settings"],
  ["Connections", "/sources"],
  ["Add a connection", "/sources/add"],
  ["A mesh over MQTT", "/sources/add/internet"],
  ["Set up by hand", "/sources/settings"],
  ["A new radio", "/sources/settings/new-radio"],
  ["A new server", "/sources/settings/new-server"],
  ["Channel passwords", "/sources/settings/channels"],
  ["Alerts", "/settings/alerts"],
  ["Tell me when", "/settings/alerts/new"],
  ["Phone app", "/settings/phone"],
  ["New phone connection", "/settings/phone/new"],
  ["Tailscale token", "/settings/phone/token"],
  ["Saved messages", "/settings/messages"],
  ["Updates", "/settings/updates"],
  ["Appearance", "/settings/appearance"],
  ["Account", "/settings/account"],
  ["Password", "/settings/account/password"],
  ["Signed-in browsers", "/settings/account/browsers"],
  ["Access", "/settings/access"],
  ["New API key", "/settings/access/new"],
  ["Storage", "/settings/storage"],
  ["AI and weather", "/settings/analysis"],
  ["Add a place", "/settings/analysis/new-place"],
  ["Plugins", "/settings/plugins"],
  ["Catalog", "/catalog"],
] as const;

/** Look at one address in both themes. */
async function checkScreen(
  page: Page,
  screen: string,
  path: string,
  then: () => Promise<void> = async () => undefined,
): Promise<void> {
  // The catalog shows a loading state as one of its examples.
  const catalog = screen === "Catalog";
  await test.step(screen, async () => {
    await page.goto(path, { waitUntil: "domcontentloaded" });
    await expect(page.locator("h1:visible")).toHaveCount(1);
    if (!catalog) await settled(page);
    await expect(page.locator('[data-boundary-state="failed"]')).toHaveCount(0);
    await then();
    if (!catalog) await expectTidy(page);
    // The handle of the sheet in a narrow window is not a part of a page.
    if (!catalog && page.viewportSize()?.width === 1280)
      await expectSimple(page);
    if (screen === "Settings")
      await openDetails(page.locator("#main details.advanced"));
    for (const theme of ["light", "dark"] satisfies Theme[]) {
      await test.step(theme, async () => {
        await page.emulateMedia({ colorScheme: theme });
        await expect(root(page)).toHaveCSS("color-scheme", theme);
        if (catalog) {
          await expectReflow(page);
          await expectNoViolations(page);
        } else await expectAccessible(page);
      });
    }
  });
}

const phone = `/settings/phone/${node.id}`;

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 844, height: 390 },
  { width: 390, height: 780 },
  { width: 320, height: 640 },
]) {
  test(`checks every screen in both themes at ${viewport.width} by ${viewport.height}`, async ({
    page,
    request,
  }) => {
    test.setTimeout(150_000);
    await page.setViewportSize(viewport);
    await logIn(page, request);
    const item = attentionItem();
    await page.route("**/api/v1/attention", (route) =>
      route.fulfill({ json: { items: [item], total: 1, alerts_offer: true } }),
    );
    for (const [screen, path] of screens)
      await checkScreen(page, screen, path, async () => {
        if (screen === "Map" || screen === "Topology")
          await ready(page, screen === "Map" ? "map" : "topology");
        else if (screen === "Alerts")
          await expect(
            page.getByRole("list", { name: "Needs a look" }),
          ).toContainText(item.title);
      });
  });

  test(`checks one item of each list in both themes at ${viewport.width} by ${viewport.height}`, async ({
    page,
    request,
  }) => {
    test.setTimeout(90_000);
    await page.setViewportSize(viewport);
    await logIn(page, request);
    const { links, traffic } = (await (
      await page.request.get("/api/v1/workspace?network=fixture-meshtastic")
    ).json()) as Workspace;
    await new MessageService().install(page);
    await new PublicationMock([published()]).install(page);
    await mockCommands(page, { history: [recorded()] });
    await mockKey(page);
    const open = (kind: string, id = ""): string =>
      `/map${fixtureMesh}&selected_kind=${kind}&selected=${encodeURIComponent(id)}`;
    for (const [screen, path, text] of [
      ["A line", open("link", links[0]?.id), "hears"],
      ["A packet", open("packet", traffic[0]?.id), "Advanced packet details"],
      ["Remote requests", selected("requests"), "Ask this radio for"],
      ["Public key", selected("key"), "Trust the other key"],
      ["A conversation", `/messages/${CHANNEL}`, "Fictional report"],
      ["A rule", "/rules/new", "Choose a starting point"],
      ["A phone connection", phone, node.settings.name],
      ["Its settings", `${phone}/settings`, "Radio"],
      ["Its names", `${phone}/name`, "ht-ridge"],
      ["A new name", `${phone}/name/new`, "Add name"],
    ] as const)
      await checkScreen(page, screen, path, async () => {
        await expect(page.locator("#main")).toContainText(text);
        if (screen === "A packet")
          await expect(page.locator("#main")).toContainText("Radio info");
      });
  });
}
