import { expect, type Locator, type Page } from "@playwright/test";

type Place = "Map" | "Messages" | "Ask" | "Settings";
type WorkspaceView = "Map" | "Topology" | "Traffic" | "Nodes" | "Links";
type SettingsPage =
  | "Connections"
  | "Alerts"
  | "Phone app"
  | "Appearance"
  | "Account"
  | "Traffic"
  | "Links"
  | "Topology"
  | "Rules"
  | "Storage"
  | "AI and weather"
  | "Sharing and access"
  | "Plugins";

type RadioPage =
  | "Place on the map"
  | "Remote requests"
  | "Public key"
  | "Previous IDs"
  | "Details";

/** A page below a main place shows Back where a main place shows the places. */
export const backLink = (page: Page): Locator =>
  page.locator("#main > a.app-panel-back");

/** Go to one of the four main places as a person does: back first, then across. */
export async function openPlace(page: Page, name: Place): Promise<void> {
  const place = page
    .getByRole("navigation", { name: "Main", exact: true })
    // A place with alerts also names them.
    .getByRole("link", { name: new RegExp(`^${name}(,|$)`) });
  await expect(place.or(backLink(page))).toBeVisible();
  for (let step = 0; step < 3 && !(await place.isVisible()); step += 1)
    await backLink(page).click();
  await place.click();
  await expect(place).toHaveAttribute("aria-current", "page");
}

/** Open a page from Settings, also when it stands under Advanced. */
export async function openSettings(
  page: Page,
  name: SettingsPage,
): Promise<void> {
  await openPlace(page, "Settings");
  const link = page
    .locator("#main .link-row")
    .filter({ has: page.getByText(name, { exact: true }) });
  if (!(await link.isVisible())) await openAdvanced(page);
  await link.click();
  await expect(
    page.getByRole("heading", { level: 1, name, exact: true }),
  ).toBeVisible();
}

export async function openDetails(details: Locator): Promise<void> {
  if ((await details.getAttribute("open")) === null)
    await details.locator("> summary").click();
  await expect(details).toHaveAttribute("open", "");
}

/** Every page has at most one section with settings that few people need. */
export async function openAdvanced(page: Page): Promise<Locator> {
  const advanced = page.locator("#main details.advanced");
  await openDetails(advanced);
  return advanced;
}

/** Every radio with its details. The map panel shows the short list. */
export async function openView(page: Page, view: WorkspaceView): Promise<void> {
  if (view === "Map") await openPlace(page, "Map");
  else if (view === "Nodes") {
    await openPlace(page, "Map");
    await page.getByRole("link", { name: /^Show all \d/ }).click();
  } else await openSettings(page, view);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-view",
    view.toLowerCase(),
  );
}

/** The filters of a mesh view. The lists also have their single rows and exact values in it. */
export function mapOptions(page: Page): Locator {
  return page
    .getByTestId("mesh-workspace")
    .locator("details.advanced")
    .filter({ hasText: /^\s*Filters(,| and )/ });
}

export async function openMapOptions(page: Page): Promise<Locator> {
  const options = mapOptions(page);
  await openDetails(options);
  return options;
}

/** Every report about a link, with its direction, evidence, and samples. */
export async function openReports(page: Page): Promise<Locator> {
  return (await openMapOptions(page)).getByRole("region", {
    name: "Every report about a link",
    exact: true,
  });
}

/** The page of the selected radio, link, or packet. */
export function selectionPanel(page: Page): Locator {
  return page.getByTestId("mesh-selection");
}

/** Takes the focus when the page of a radio, a connection, or a packet opens. */
export const selectionHeading = (page: Page): Locator =>
  page.locator("#mesh-inspector-heading");

/** A radio in the list of the panel, on the map and in the graph. */
export const radioRow = (page: Page, name: RegExp): Locator =>
  page.locator(".radio-rows, .mesh-node-list").getByRole("button", { name });

/** The advanced section of the page of a radio, a connection, or a packet. */
export async function openInspector(page: Page): Promise<Locator> {
  const advanced = selectionPanel(page).locator("details.advanced");
  await openDetails(advanced);
  return advanced;
}

/** Open a page of the radio that is open. Its advanced section leads there. */
export async function openRadioPage(
  page: Page,
  name: RadioPage,
): Promise<Locator> {
  const advanced = await openInspector(page);
  await advanced
    .locator(".link-row")
    .filter({ has: page.getByText(name, { exact: true }) })
    .click();
  await expect(selectionHeading(page)).toHaveText(name);
  return selectionPanel(page);
}

/** One exact value of a list of names and values. */
export const fact = (within: Locator, name: string): Locator =>
  within
    .locator(".fact-grid > div")
    .filter({ has: within.page().getByText(name, { exact: true }) })
    .locator("dd");

/** Move to an address inside the open application, as Back and Forward do. */
export async function moveTo(page: Page, address: string): Promise<void> {
  await page.evaluate((target) => {
    history.pushState(null, "", target);
    dispatchEvent(new PopStateEvent("popstate"));
  }, address);
}

/** Every page then offers to refresh, because the stream does not. */
export async function stopLiveUpdates(page: Page): Promise<void> {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  await page.route("**/api/v1/events*", (route) => route.abort("failed"));
}

async function refreshButton(page: Page): Promise<Locator> {
  // While live updates are stopped, the notice offers it on every page. It
  // comes when the first attempt has failed.
  const refresh = page
    .locator("#main")
    .getByRole("button", { name: /^(Refresh now|Check access again)$/ });
  if (!(await refresh.first().isVisible()) && (await mapOptions(page).count()))
    await openMapOptions(page);
  return refresh.first();
}

/** Read the observations and the permissions again without leaving the page. */
export async function refreshObservations(page: Page): Promise<void> {
  await (await refreshButton(page)).click();
}

/** Refresh with a session that has ended, and return the dialog to sign in. */
export async function refreshExpiredSession(page: Page): Promise<Locator> {
  const dialog = page.getByRole("dialog", { name: "Sign in to continue" });
  // BunnyUI also reads again by itself. When that read is first, the dialog
  // is already open, and nobody can press the button behind it.
  await expect(async () => {
    if (!(await dialog.isVisible()))
      await (await refreshButton(page)).click({ timeout: 1_000 });
    await expect(dialog).toBeVisible();
  }).toPass({ timeout: 30_000 });
  return dialog;
}

/** Ask the map for every radio, as a person does from an empty place. */
export async function showAllRadios(page: Page): Promise<void> {
  await page.locator(".renderer-canvas canvas").focus();
  await page.keyboard.press("Enter");
  await page
    .getByRole("group", { name: "This place on the map", exact: true })
    .getByRole("button", { name: "Show all radios", exact: true })
    .click();
}

/** The middle of the part of the map that the panel leaves clear, on the canvas. */
export async function clearCenter(
  page: Page,
): Promise<{ x: number; y: number }> {
  const canvas = await page.locator(".renderer-canvas").boundingBox();
  const clear = await page.locator(".renderer-clear").boundingBox();
  if (!canvas || !clear) throw new Error("The map must be visible");
  return {
    x: clear.x - canvas.x + clear.width / 2,
    y: clear.y - canvas.y + clear.height / 2,
  };
}

/** The button for what the lines mean and which are shown, on the map or in the graph. */
export const legendButton = (page: Page): Locator =>
  page.getByLabel(/^(Map|Graph) legend$/).and(page.locator("summary"));

/** Open the legend, and wait for its content, which loads at the first use. */
export async function openLegend(page: Page): Promise<void> {
  await legendButton(page).click();
  await expect(
    page.getByRole("heading", { name: "What the lines mean", exact: true }),
  ).toBeVisible();
}

export const lineSwitch = (
  page: Page,
  name: "All known connections" | "Radio lines" | "MQTT lines",
): Locator => page.getByRole("switch", { name, exact: true });

/** Show the lines between other radios too, and close the legend. */
export async function showAllLines(page: Page): Promise<void> {
  await openLegend(page);
  await lineSwitch(page, "All known connections").check();
  await page.keyboard.press("Escape");
  await expect(legendButton(page)).toBeFocused();
}

/** The buttons that move the graph. */
export const panControls = (page: Page): Locator =>
  page.locator(".renderer-controls details").filter({
    has: page.getByLabel("Move the graph", { exact: true }),
  });

/** Replace the event stream so that the test decides when events arrive. */
export async function controlEvents(page: Page): Promise<void> {
  await page.addInitScript(() => {
    class ControlledEventSource extends EventTarget {
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onmessage: (() => void) | null = null;
      closed = false;
      constructor() {
        super();
        window.addEventListener("test:mesh-event", (event) => {
          if (!this.closed)
            this.dispatchEvent(
              new Event((event as CustomEvent<string>).detail),
            );
        });
        queueMicrotask(() => {
          if (!this.closed) this.onopen?.();
        });
      }
      close(): void {
        this.closed = true;
      }
    }
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
    Object.defineProperty(window, "EventSource", {
      value: ControlledEventSource,
      configurable: true,
    });
  });
}

export async function emitEvent(
  page: Page,
  kind = "source.observation",
): Promise<void> {
  await page.evaluate((detail) => {
    window.dispatchEvent(new CustomEvent("test:mesh-event", { detail }));
  }, kind);
}
