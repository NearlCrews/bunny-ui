import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Snapshot,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import { expectNoViolations } from "./page-checks";
import {
  backLink,
  clearCenter,
  fact,
  openInspector,
  openMapOptions,
  openRadioPage,
  radioRow,
  selectionHeading,
  selectionPanel,
} from "./workspace-controls";

const state = process.env.BUNNY_UI_BROWSER_STATE;
if (!state) throw new Error("Use the owned compiled-browser fixture runner");
const metadata: {
  fixture_only: boolean;
  origin: string;
  username: string;
  password_file: string;
  setup_token_file: string;
} = JSON.parse(readFileSync(resolve(state, "browser.json"), "utf8"));
if (!metadata.fixture_only || new URL(metadata.origin).hostname !== "127.0.0.1")
  throw new Error("An isolated loopback fixture is required");
const password = readFileSync(metadata.password_file, "utf8").trim();
let authenticatedState: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.beforeAll(async ({ request }) => {
  const status = await request.get(`${metadata.origin}/api/v1/setup/status`);
  const setup = (await status.json()) as { claimed: boolean };
  if (!setup.claimed) {
    const created = await request.post(`${metadata.origin}/api/v1/setup`, {
      headers: { Origin: metadata.origin },
      data: {
        setup_token: readFileSync(metadata.setup_token_file, "utf8").trim(),
        username: metadata.username,
        password,
      },
    });
    expect([200, 201]).toContain(created.status());
  }
  const signedIn = await request.post(`${metadata.origin}/api/v1/auth/login`, {
    headers: { Origin: metadata.origin },
    data: { username: metadata.username, password },
  });
  expect(signedIn.status()).toBe(200);
  authenticatedState = await request.storageState();
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

test.beforeEach(async ({ context }) => {
  await context.addCookies(authenticatedState.cookies);
});

async function openView(page: Page, mode: "map" | "topology"): Promise<void> {
  await page.goto(`/${mode}`);
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  await ready(page, mode);
}

async function ready(page: Page, mode: "map" | "topology"): Promise<void> {
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-renderer", mode);
  await expect(surface).toHaveAttribute("data-ready", "true");
  await expect(surface).toHaveAttribute("data-webgl2", "true");
}

function syntheticNode(
  id: string,
  name: string,
  longitude: number,
  latitude: number,
  options: {
    watched?: boolean;
    freshness?: "fresh" | "stale" | "unknown";
    positionFreshness?: "fresh" | "stale" | "unknown";
    lastHeard?: string | null;
  } = {},
): Workspace["nodes"][number] {
  const position = {
    longitude,
    latitude,
    precision_m: null,
    origin: "reported",
    observed_at: "2026-12-23T11:30:00Z",
    freshness: options.positionFreshness ?? "fresh",
  };
  return {
    id,
    name,
    protocol: "meshtastic",
    network_id: "fixture-meshtastic",
    source_id: "fixture-meshtastic-radio",
    watched: options.watched ?? false,
    context_only: false,
    last_heard:
      options.lastHeard === undefined
        ? "2026-12-23T11:30:00Z"
        : options.lastHeard,
    freshness: options.freshness ?? "fresh",
    position,
    position_history: [position],
  };
}

function syntheticLink(
  id: string,
  transmitter: string,
  receiver: string,
  evidence = "local_reception",
): Workspace["links"][number] {
  return {
    id,
    transmitter,
    receiver,
    reporter: receiver,
    source_id: "fixture-meshtastic-radio",
    evidence,
    snr_db: 6.5,
    observed_at: "2026-12-23T11:30:00Z",
    sample_count: 1,
    known_signal_samples: 1,
    freshness: "fresh",
    provenance: "synthetic browser regression link",
    possibly_cached_repeats: 0,
    freshness_seconds: 7200,
  };
}

/**
 * Label-aware framing can offset the edge from the middle of the clear part.
 * This hits the painted edge itself, through the real mouse and GPU picking path.
 */
async function clickEdge(page: Page): Promise<void> {
  const canvas = page.locator(".renderer-canvas");
  const middle = await clearCenter(page);
  const rendered = (await canvas.screenshot()).toString("base64");
  const point = await page.evaluate(
    async ({ encoded, center }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${encoded}`;
      await image.decode();
      const sample = document.createElement("canvas");
      sample.width = image.width;
      sample.height = image.height;
      const context = sample.getContext("2d");
      if (!context)
        throw new Error("A screenshot sampling context is required");
      context.drawImage(image, 0, 0);
      const pixels = context.getImageData(0, 0, image.width, image.height).data;
      // A thin line can lie between two rows, so take the brightest pixel.
      let best = { x: 0, y: 0, light: 90 };
      for (let x = center - 12; x <= center + 12; x += 1)
        for (
          let y = Math.floor(image.height * 0.2);
          y < image.height * 0.8;
          y += 1
        ) {
          const offset = (y * image.width + x) * 4;
          const light = Math.min(...pixels.slice(offset, offset + 3));
          if (light > best.light) best = { x, y, light };
        }
      return best.y ? { x: best.x, y: best.y } : null;
    },
    { encoded: rendered, center: Math.floor(middle.x) },
  );
  if (!point)
    throw new Error("A visible edge must cross the middle of the clear part");
  await canvas.click({ position: point });
}

test("supports map edge clicks, safe selected labels, and dark scale styling offline", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  const external: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      external.push(url.href);
      await route.abort();
      return;
    }
    if (url.pathname === "/api/v1/workspace") {
      const response = await route.fetch();
      const payload = (await response.json()) as Workspace;
      const nodes = [
        syntheticNode("edge-west", "<b>Alpha & <img src=x></b>", 11.0, 45.0, {
          watched: true,
        }),
        syntheticNode("edge-east", "Beta Relay", 11.4, 45.0, { watched: true }),
      ];
      const links = [syntheticLink("edge-link-1", "edge-west", "edge-east")];
      await route.fulfill({
        response,
        json: {
          ...payload,
          nodes,
          links,
          statistics: {
            ...payload.statistics,
            nodes: nodes.length,
            positioned_nodes: nodes.length,
            link_samples: links.length,
          },
          bounds: {
            ...payload.bounds,
            total_nodes: nodes.length,
            total_links: links.length,
          },
        },
      });
      return;
    }
    await route.continue();
  });

  await openView(page, "map");

  const scaleBackground = await page
    .locator(".maplibregl-ctrl-scale")
    .evaluate((element) => getComputedStyle(element).backgroundColor);
  const channels = scaleBackground.match(/\d+/g)?.map(Number) ?? [];
  expect(channels.length).toBeGreaterThanOrEqual(3);
  expect(channels[0] ?? 255).toBeLessThan(80);
  expect(channels[1] ?? 255).toBeLessThan(80);
  expect(channels[2] ?? 255).toBeLessThan(80);

  await openMapOptions(page);
  await page.getByLabel("Show every line", { exact: true }).check();
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-visible-link-count",
    "1",
  );
  await ready(page, "map");

  await clickEdge(page);

  await expect(selectionHeading(page)).toHaveText(
    "<b>Alpha & <img src=x></b> and Beta Relay",
  );
  await expect(await openInspector(page)).toContainText(
    "<b>Alpha & <img src=x></b>",
  );

  await backLink(page).click();
  await radioRow(page, /Alpha/).click();
  await ready(page, "map");

  const selectedLabel = page.locator(
    '.renderer-map-label[data-selected="true"]',
  );
  await expect(selectedLabel).toBeVisible();
  await expect(selectedLabel).toHaveText("<b>Alpha & <img src=x></b>");
  await expect(selectedLabel.locator("b, img")).toHaveCount(0);
  await expect(selectedLabel).toHaveCSS("pointer-events", "none");
  expect(external).toEqual([]);
  expect(errors).toEqual([]);
});

test("frames antimeridian nodes along the shortest arc and renders clickable cross-dateline links", async ({
  page,
}) => {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      await route.abort();
      return;
    }
    if (url.pathname === "/api/v1/workspace") {
      const response = await route.fetch();
      const payload = (await response.json()) as Workspace;
      const nodes = [
        syntheticNode("anti-west", "West 179", 179.0, 10.0, { watched: true }),
        syntheticNode("anti-east", "East -179", -179.0, 10.0, {
          watched: true,
        }),
      ];
      const links = [syntheticLink("anti-link", "anti-west", "anti-east")];
      await route.fulfill({
        response,
        json: {
          ...payload,
          nodes,
          links,
          statistics: {
            ...payload.statistics,
            nodes: nodes.length,
            positioned_nodes: nodes.length,
            link_samples: links.length,
          },
          bounds: {
            ...payload.bounds,
            total_nodes: nodes.length,
            total_links: links.length,
          },
        },
      });
      return;
    }
    await route.continue();
  });

  await openView(page, "map");
  await openMapOptions(page);
  await page.getByLabel("Show every line", { exact: true }).check();
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-visible-link-count",
    "1",
  );
  await ready(page, "map");

  const canvas = page.locator(".renderer-canvas");
  const canvasBox = await canvas.boundingBox();
  if (!canvasBox) throw new Error("Map canvas has no dimensions");

  const westLabel = page.locator(
    '.renderer-map-label[data-node-id="anti-west"]',
  );
  const eastLabel = page.locator(
    '.renderer-map-label[data-node-id="anti-east"]',
  );
  await expect(westLabel).toBeVisible();
  await expect(eastLabel).toBeVisible();
  const westBox = await westLabel.boundingBox();
  const eastBox = await eastLabel.boundingBox();
  if (!westBox || !eastBox) throw new Error("Antimeridian labels missing");
  expect(westBox.x).toBeGreaterThanOrEqual(canvasBox.x);
  expect(eastBox.x + eastBox.width).toBeLessThanOrEqual(
    canvasBox.x + canvasBox.width,
  );
  expect(westBox.x).toBeLessThan(eastBox.x);

  // Off the middle, so that a click cannot meet a label there.
  const middle = await clearCenter(page);
  await canvas.click({ position: { x: middle.x - 80, y: middle.y } });
  await expect(selectionHeading(page)).toHaveText("West 179 and East -179");
});

test("presents unknown position age and unknown node activity separately from stale and fresh", async ({
  page,
}) => {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      await route.abort();
      return;
    }
    if (url.pathname === "/api/v1/workspace") {
      const response = await route.fetch();
      const payload = (await response.json()) as Workspace;
      const nodes = [
        syntheticNode("node-fresh", "Fresh Node", 11.0, 45.0, {
          freshness: "fresh",
          positionFreshness: "fresh",
        }),
        syntheticNode("node-stale", "Stale Node", 11.1, 45.0, {
          freshness: "stale",
          positionFreshness: "stale",
        }),
        syntheticNode("node-unknown", "Unknown Age Node", 11.2, 45.0, {
          freshness: "unknown",
          positionFreshness: "unknown",
          lastHeard: null,
        }),
      ];
      await route.fulfill({
        response,
        json: {
          ...payload,
          nodes,
          links: [],
          statistics: {
            ...payload.statistics,
            nodes: nodes.length,
            positioned_nodes: nodes.length,
          },
          bounds: {
            ...payload.bounds,
            total_nodes: nodes.length,
            total_links: 0,
          },
        },
      });
      return;
    }
    await route.continue();
  });

  await openView(page, "map");

  const unknownRow = radioRow(page, /Unknown Age Node/);
  await expect(unknownRow).not.toContainText("ago");

  await unknownRow.click();
  await expect(selectionPanel(page)).toContainText("Not in this period");
  const place = await openRadioPage(page, "Place on the map");
  await expect(
    place
      .locator(".fact-rows > div")
      .filter({ has: page.getByText("Known since", { exact: true }) }),
  ).toContainText("Unknown");
  await backLink(page).click();
  const details = await openRadioPage(page, "Details");
  await expect(fact(details, "Last heard")).toHaveText("Not heard");
  await expect(fact(details, "Age")).toHaveText("Unknown");
});

test("keeps map controls enabled, preserves focus, and avoids live-region chatter during background updates", async ({
  page,
}) => {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      await route.abort();
      return;
    }
    await route.continue();
  });

  await openView(page, "map");

  const status = page.getByTestId("renderer-status");
  await expect(status).not.toHaveAttribute("role", "status");
  await expect(status).not.toHaveAttribute("aria-live", /.+/);
  const announcement = page.getByTestId("renderer-announcement");
  await expect(announcement).toHaveText("");

  const zoomIn = page.getByRole("button", { name: "Zoom in map", exact: true });
  await zoomIn.focus();
  await expect(zoomIn).toBeFocused();

  const workspaceShell = page.getByTestId("mesh-workspace");
  const surface = page.getByTestId("renderer-surface");
  const initialCursor =
    (await workspaceShell.getAttribute("data-cursor")) ?? "";
  const initialRevision = Number(
    await surface.getAttribute("data-rendered-revision"),
  );

  const snapshotResponse = await page.request.get("/api/v1/snapshot");
  const snapshot = (await snapshotResponse.json()) as Snapshot;
  const ridge = snapshot.nodes.find((node) => node.id === "fixture-ridge");
  expect(ridge).toBeDefined();
  const toggle = await page.request.put("/api/v1/nodes/fixture-ridge/watched", {
    headers: { Origin: metadata.origin, "Idempotency-Key": randomUUID() },
    data: { watched: !ridge?.watched },
  });
  expect(toggle.status()).toBe(202);

  await expect(workspaceShell).not.toHaveAttribute(
    "data-cursor",
    initialCursor,
  );
  await expect
    .poll(async () =>
      Number(await surface.getAttribute("data-rendered-revision")),
    )
    .toBeGreaterThan(initialRevision);
  await ready(page, "map");

  await expect(zoomIn).toBeEnabled();
  await expect(zoomIn).toBeFocused();
  await expect(announcement).toHaveText("");
});

/** Answers the query of the mesh with these radios and links. The scene can change later. */
async function mockMesh(
  page: Page,
  scene: () => Pick<Workspace, "nodes" | "links">,
): Promise<void> {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:") {
      await route.abort();
      return;
    }
    if (url.pathname !== "/api/v1/workspace") {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    const { nodes, links } = scene();
    await route.fulfill({
      response,
      json: {
        ...payload,
        nodes,
        links,
        statistics: {
          ...payload.statistics,
          nodes: nodes.length,
          positioned_nodes: nodes.length,
          link_samples: links.length,
        },
        bounds: {
          ...payload.bounds,
          total_nodes: nodes.length,
          total_links: links.length,
        },
      },
    });
  });
}

/** The person's radio, and others that it can reach. */
const starNodes = (count: number): Workspace["nodes"] => [
  {
    ...syntheticNode("star-own", "Star Own", 11, 45),
    own_source_id: "fixture-meshtastic-radio",
  },
  ...Array.from({ length: count }, (_, index) =>
    syntheticNode(`star-${index}`, `Star ${index}`, 11.2, 45, {
      lastHeard: `2026-12-23T11:${String(59 - index).padStart(2, "0")}:00Z`,
    }),
  ),
];

test("draws every line of a graph, and opens a link on a press", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await mockMesh(page, () => ({
    nodes: [
      syntheticNode("topo-a", "Topo Alpha", 11.0, 45.0),
      syntheticNode("topo-b", "Topo Beta", 11.2, 45.0),
    ],
    links: [
      syntheticLink("topo-link", "topo-a", "topo-b", "reported_neighbor"),
    ],
  }));

  await openView(page, "topology");
  const surface = page.getByTestId("renderer-surface");
  await expect(page.locator("#main")).toContainText("Choose a radio.");
  await expect(surface).toHaveAttribute("data-visible-link-count", "1");
  await ready(page, "topology");

  await clickEdge(page);

  await expect(selectionHeading(page)).toHaveText("Topo Alpha and Topo Beta");
});

test("draws the lines of 30 neighbors, and counts the radios without one", async ({
  page,
}) => {
  const nodes = starNodes(33);
  await mockMesh(page, () => ({
    nodes,
    links: nodes
      .slice(1, 31)
      .map(({ id }) => syntheticLink(`line-${id}`, id, "star-own")),
  }));
  await openView(page, "topology");
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-visible-link-count", "30");
  await expect(surface).toHaveAttribute("data-visible-node-count", "31");
  await expect(page.locator("#main")).toContainText(
    "Choose a radio. 3 radios without a known line are not drawn.",
  );
  await expect(page.locator(".renderer-empty")).toHaveCount(0);
});

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
])
  test(`explains a graph without a line at ${viewport.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    const nodes = starNodes(40);
    let links: Workspace["links"] = [];
    await mockMesh(page, () => ({ nodes, links }));
    const commands: string[] = [];
    page.on("request", (request) => {
      if (!["GET", "HEAD"].includes(request.method()))
        commands.push(request.url());
    });
    await openView(page, "topology");

    const statement = page.locator(".renderer-empty");
    await expect(statement.getByRole("heading")).toHaveText(
      "BunnyUI does not know yet who hears whom",
    );
    await expect(statement).toContainText("reports its neighbors");
    await expect(page.locator("#main")).not.toContainText("not drawn");
    const controls = page.locator(".renderer-controls");
    await expect(controls.getByRole("button")).toHaveCount(1);
    await expect(
      controls.getByRole("button", { name: "Pause live updates", exact: true }),
    ).toBeVisible();
    await expect(controls.locator("summary")).toHaveCount(0);
    await expectNoViolations(page);
    const text = await statement.boundingBox();
    const panel = await page.locator(".app-panel").boundingBox();
    if (!text || !panel)
      throw new Error("Expected the statement and the panel");
    expect(
      text.x >= panel.x + panel.width || text.y + text.height <= panel.y,
    ).toBe(true);

    // The radio that was heard last, whose page can trace the route.
    await statement.getByRole("button", { name: "Open Star 0" }).click();
    await expect(selectionHeading(page)).toHaveText("Star 0");
    await expect(selectionHeading(page)).toBeFocused();
    expect(commands).toEqual([]);

    // The next read brings a line, and the graph replaces the statement.
    links = [syntheticLink("line-new", "star-0", "star-own")];
    await page.reload();
    await ready(page, "topology");
    await expect(statement).toHaveCount(0);
    if (viewport.width === 390)
      await page.getByLabel("Graph tools", { exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Zoom in graph", exact: true }),
    ).toBeVisible();
  });

test("says that filters hide the lines of a graph, and clears them", async ({
  page,
}) => {
  const nodes = starNodes(3);
  let links: Workspace["links"] = [];
  await mockMesh(page, () => ({ nodes, links }));
  await page.goto("/topology?search=Star");
  await ready(page, "topology");
  const statement = page.locator(".renderer-empty");
  await expect(statement.getByRole("heading")).toHaveText(
    "No line matches your filters",
  );
  links = [syntheticLink("line-new", "star-0", "star-own")];
  await statement
    .getByRole("button", { name: "Clear filters", exact: true })
    .click();
  await expect(page).toHaveURL("/topology");
  await expect(statement).toHaveCount(0);
  await expect(page.locator("#page-heading")).toBeFocused();
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-visible-link-count",
    "1",
  );
});
