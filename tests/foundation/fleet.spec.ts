import { expect, type Page, test } from "@playwright/test";
import type {
  FleetRadio,
  PageFleetRadio,
} from "../../contracts/foundation-client/types.gen";
import { renewedSignIn } from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectReflow,
  tabTo,
  withPermissions,
} from "./page-checks";
import { radio, serve } from "./radio-mesh";
import {
  backLink,
  openAdvanced,
  openDetails,
  selectionHeading,
} from "./workspace-controls";

const signIn = renewedSignIn();
test.beforeEach(async ({ page, context, request }) => {
  await signIn(context, request);
  await page.addInitScript(() =>
    localStorage.setItem("bunnyui.basemap", "none"),
  );
});

const row: FleetRadio = {
  id: "grove:7",
  name: "Alder Grove",
  protocol: "meshcore",
  network_id: "north-meadow",
  native_id: "A".repeat(64),
  sources: [
    {
      source_id: "base",
      source_name: "Field Cabin",
      transport: "serial",
      kind: "connection",
      state: "upstream_unavailable",
      reported_at: null,
    },
    {
      source_id: "other",
      source_name: "Orchard",
      transport: "tcp",
      kind: "observation",
      state: null,
      reported_at: "2026-12-23T08:00:00Z",
    },
  ],
  last_heard_at: null,
  firmware_reports: [
    { version: "demo.1", source_id: "base", reported_at: null },
    {
      version: "demo.2",
      source_id: "other",
      reported_at: "2026-12-23T08:00:00Z",
    },
  ],
};
const items = (
  rows: FleetRadio[],
  total = rows.length,
  next: string | null = null,
): PageFleetRadio => ({
  total,
  items: rows,
  next_cursor: next,
  cursor: "fictional",
  changed_since_start: false,
});

function observeRequests(page: Page) {
  const changes: string[] = [];
  const fleetReads: URL[] = [];
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (!url.pathname.startsWith("/api/v1/")) return;
    if (req.method() !== "GET") changes.push(`${req.method()} ${url.pathname}`);
    if (url.pathname.startsWith("/api/v1/fleet")) fleetReads.push(url);
  });
  return { changes, fleetReads };
}

test("opens the fleet and a stored radio from Settings against the fixture service", async ({
  page,
}) => {
  const { changes, fleetReads } = observeRequests(page);
  await page.goto("/settings");
  await openAdvanced(page);
  await page.getByRole("link", { name: /^Radio management/ }).click();
  const input = page.getByRole("searchbox", {
    name: "Find a radio by name or ID",
  });
  await input.fill("Fixture Ridge");
  await input.press("Enter");
  const ridge = page.getByRole("link", { name: /^Fixture Ridge/ });
  await tabTo(ridge);
  await ridge.press("Enter");
  await expect(
    page.getByRole("heading", { level: 1, name: "Fixture Ridge" }),
  ).toBeFocused();
  await expect(
    page.getByText("Observation only", { exact: true }),
  ).toBeVisible();
  await backLink(page).click();
  await expect(ridge).toBeFocused();
  await expect(input).toHaveValue("Fixture Ridge");
  expect(
    fleetReads.some(
      (url) => url.searchParams.get("search") === "Fixture Ridge",
    ),
  ).toBe(true);
  expect(changes).toEqual([]);
});

test("filters and pages a large fleet, with separate firmware reports and connection times", async ({
  page,
}) => {
  const { changes, fleetReads } = observeRequests(page);
  await withPermissions(page, ["observe:read"]);
  await page.route("**/api/v1/fleet**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname !== "/api/v1/fleet") return route.fulfill({ json: row });
    const params = url.searchParams;
    if (params.get("search") === "missing")
      return route.fulfill({ json: items([]) });
    if (params.has("protocol") || params.has("page_cursor"))
      return route.fulfill({
        json: items([row], params.has("protocol") ? 1 : 5000),
      });
    return route.fulfill({
      json: items(
        Array.from({ length: 25 }, (_, i) => ({
          ...row,
          name: `Meadow ${i}`,
          id: `meadow-${i}`,
          sources: [],
          firmware_reports: [],
        })),
        5000,
        "fictional-page-two",
      ),
    });
  });
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/settings/radios");
  await expect(
    page.getByRole("list", { name: "Radios" }).getByRole("link"),
  ).toHaveCount(25);
  expect(fleetReads).toHaveLength(1);
  await page.getByRole("button", { name: "Next page" }).click();
  const grove = page.getByRole("link", { name: /^Alder Grove/ });
  await expect(grove).toBeVisible();
  expect(fleetReads.at(-1)?.searchParams.get("page_cursor")).toBe(
    "fictional-page-two",
  );
  await page.getByRole("button", { name: "Previous page" }).click();
  await openAdvanced(page);
  await page.getByLabel("Protocol", { exact: true }).selectOption("meshcore");
  await page.getByLabel("Mesh group ID").fill("north-meadow");
  await page.getByLabel("Connection", { exact: true }).selectOption("bound");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(grove).toBeVisible();
  expect(
    Object.fromEntries(fleetReads.at(-1)?.searchParams ?? []),
  ).toMatchObject({
    protocol: "meshcore",
    network: "north-meadow",
    attachment: "bound",
    limit: "25",
  });
  await page.getByText("Filter radios", { exact: true }).click();
  await expectReflow(page);
  await captureReference(page, "fleet", "fleet-compact");
  await grove.click();
  await expect(
    page.getByRole("heading", { name: "Alder Grove" }),
  ).toBeVisible();
  const facts = page.locator(".fact-rows");
  await expect(facts).toContainText(/Last heard\s*Unknown/);
  await expect(facts).toContainText(/Firmware\s*Reports differ/);
  await expect(page.getByText(/USB cable, Disconnected/)).toBeVisible();
  await page.getByText("Firmware reports", { exact: true }).click();
  await expect(page.getByText("demo.2", { exact: true })).toBeVisible();
  await expectReflow(page);
  await expectAccessible(page);
  await page.goBack();
  await expect(grove).toBeFocused();
  await page
    .getByRole("searchbox", { name: "Find a radio by name or ID" })
    .fill("missing");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("No radios match these filters.")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Add a connection" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(
    page.getByRole("list", { name: "Radios" }).getByRole("link"),
  ).toHaveCount(25);
  await page.setViewportSize({ width: 1440, height: 900 });
  await captureReference(page, "fleet", "fleet-desktop");
  expect(changes).toEqual([]);
});

test("returns to the selected radio and its map filters", async ({ page }) => {
  const { changes } = observeRequests(page);
  await serve(page, { nodes: [radio(row.id, row.name, null)] });
  await page.route("**/api/v1/fleet/**", (route) =>
    route.fulfill({ json: row }),
  );
  await page.goto(
    "/map?protocol=meshtastic&selected_kind=node&selected=grove%3A7",
  );
  await expect(selectionHeading(page)).toHaveText(row.name);
  const more = page
    .locator("details")
    .filter({ has: page.getByText("More about this radio", { exact: true }) });
  await openDetails(more);
  const link = page.getByRole("link", { name: /^Manage radio/ });
  await link.click();
  await expect(page.getByRole("heading", { name: row.name })).toBeFocused();
  await backLink(page).click();
  await expect(selectionHeading(page)).toHaveText(row.name);
  await expect(link).toBeFocused();
  expect(new URL(page.url()).searchParams.get("protocol")).toBe("meshtastic");
  expect(changes).toEqual([]);
});

test("refuses a direct fleet URL without observation access", async ({
  page,
}) => {
  const { changes, fleetReads } = observeRequests(page);
  await withPermissions(page, ["radio:command"]);
  await page.goto("/settings/radios/grove");
  await expect(
    page.getByText("Permission denied", { exact: true }),
  ).toBeVisible();
  expect(fleetReads).toHaveLength(0);
  expect(changes).toEqual([]);
});

test("recovers a failed read and distinguishes an empty fleet from a missing radio", async ({
  page,
}) => {
  const { changes } = observeRequests(page);
  let first = true;
  await page.route("**/api/v1/fleet**", (route) => {
    if (new URL(route.request().url()).pathname !== "/api/v1/fleet") {
      return route.fulfill({ status: 404, json: { code: "node_not_found" } });
    }
    if (first) {
      first = false;
      return route.fulfill({
        status: 503,
        json: { detail: "Saved radios are temporarily unavailable." },
      });
    }
    return route.fulfill({ json: items([]) });
  });
  await page.goto("/settings/radios");
  await expect(page.getByRole("alert")).toContainText(
    "Saved radios are temporarily unavailable.",
  );
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("No radios yet.")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Add a connection" }),
  ).toHaveAttribute("href", "/sources/add");
  await page.goto("/settings/radios/missing");
  await expect(page.getByRole("alert")).toHaveText(
    "This radio is no longer in the fleet.",
  );
  await backLink(page).click();
  await expect(page.getByText("No radios yet.")).toBeVisible();
  expect(changes).toEqual([]);
});

test("rejects details from another radio before offering management", async ({
  page,
}) => {
  const writes: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("/management") || req.method() !== "GET")
      writes.push(req.url());
  });
  await page.route("**/api/v1/fleet/another", (route) =>
    route.fulfill({ json: { ...row, protocol: "meshtastic" } }),
  );
  await page.goto("/settings/radios/another/settings/name");
  await expect(page.getByRole("alert")).toContainText(
    "These details belong to a different radio.",
  );
  await expect(page.getByText(row.name, { exact: true })).toHaveCount(0);
  expect(writes).toEqual([]);
});

test("recovers from an empty continuation and a restored database without changing filters", async ({
  page,
}) => {
  let reset = false;
  const queries: URLSearchParams[] = [];
  await page.route("**/api/v1/fleet?**", (route) => {
    const query = new URL(route.request().url()).searchParams;
    queries.push(query);
    if (!query.has("page_cursor"))
      return route.fulfill({ json: items([row], 1, "next") });
    if (!reset)
      return route.fulfill({
        json: { ...items([], 1), changed_since_start: true },
      });
    return route.fulfill({
      status: 409,
      json: {
        code: "page_epoch_changed",
        detail: "Load the list again from the start.",
      },
    });
  });
  await page.goto("/settings/radios");
  const input = page.getByRole("searchbox", {
    name: "Find a radio by name or ID",
  });
  await input.fill("Grove");
  await input.press("Enter");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText("No radios remain on this page.")).toBeVisible();
  await expect(
    page.getByText("The fleet changed while you were browsing.", {
      exact: false,
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Add a connection" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Previous page" }).click();
  reset = true;
  await page.getByRole("button", { name: "Next page" }).click();
  await page.getByRole("button", { name: "Return to first page" }).click();
  await expect(page.getByRole("link", { name: /^Alder Grove/ })).toBeVisible();
  expect(queries.at(-1)?.has("page_cursor")).toBe(false);
  expect(queries.at(-1)?.get("search")).toBe("Grove");
});
