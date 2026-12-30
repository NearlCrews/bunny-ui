import { expect, type Locator, test } from "@playwright/test";
import { POSITRON_STYLE } from "./browser-basemap";
import { renewedSignIn } from "./fixture-auth";
import { expectReflow } from "./page-checks";
import { NOW, openMap, own, radio, serve } from "./radio-mesh";
import { clearCenter, openMapOptions } from "./workspace-controls";

test.use({ hasTouch: true });

const signIn = renewedSignIn();
test.beforeEach(async ({ page, context, request }) => {
  await signIn(context, request);
  await serve(page, {
    nodes: [own, radio("meadow", "Meadow", [-83.02, 42.01])],
  });
  await page.addInitScript(() => {
    localStorage.removeItem("bunnyui.basemap");
    localStorage.setItem("bunnyui.packets", "on");
  });
  await page.route(POSITRON_STYLE, (route) =>
    route.fulfill({
      json: {
        version: 8,
        sources: {
          meadow: {
            type: "geojson",
            attribution:
              '<a href="https://example.invalid/maps">Fictional Meadow Maps</a>',
            data: { type: "FeatureCollection", features: [] },
          },
        },
        layers: [{ id: "meadow", type: "circle", source: "meadow" }],
      },
    }),
  );
  await page.route("**/api/v1/workspace/movements**", (route) =>
    route.fulfill({
      json: {
        cursor: new Date(NOW).toISOString(),
        movements: [],
        nodes: [],
        truncated: false,
      },
    }),
  );
});

async function rect(item: Locator) {
  const box = await item.boundingBox();
  if (!box) throw new Error("Expected a visible control");
  return { ...box, right: box.x + box.width, bottom: box.y + box.height };
}

for (const size of [
  { width: 320, height: 700 },
  { width: 390, height: 844 },
]) {
  test(`keeps the toolbar compact and separates packet activity from Show menu at ${size.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await openMap(page);
    const toolbar = page.getByRole("group", { name: "Controls of the map" });
    const credits = page.locator(".maplibregl-ctrl-bottom-right");
    const scale = page.locator(".maplibregl-ctrl-scale");
    const attribution = page.locator(".maplibregl-ctrl-attrib");
    const credit = attribution.getByRole("link", {
      name: "Fictional Meadow Maps",
    });
    await expect(credit).toBeVisible();
    const bar = await rect(toolbar);
    const footer = await rect(credits);
    expect(bar.height).toBeLessThanOrEqual(48);
    expect(bar.bottom).toBeLessThanOrEqual(footer.y + 1);
    expect(footer.bottom).toBeLessThanOrEqual(
      (await rect(page.locator("#main"))).y + 1,
    );
    expect((await rect(scale)).right).toBeLessThanOrEqual(
      (await rect(attribution)).x,
    );
    const toggle = attribution.getByLabel("Toggle attribution");
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(credit).toBeHidden();
    await page.keyboard.press("Enter");
    await expect(credit).toBeVisible();
    await page.getByRole("button", { name: "Hide menu", exact: true }).click();
    const reopen = page.getByRole("button", { name: "Show menu", exact: true });
    const note = page.getByRole("link", { name: /Latest packets:/ });
    await expect(note).toBeVisible();
    expect((await rect(reopen)).right + 4).toBeLessThanOrEqual(
      (await rect(note)).x,
    );
    await note.tap();
    await expect(page).toHaveURL(/\/packets$/);
    await expectReflow(page);
  });
}

test("keeps the tools available when radio details are open and restores them on the full map", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/map?selected_kind=node&selected=own");
  await expect(page.locator("#mesh-inspector-heading")).toBeVisible();
  const tools = page.getByLabel("Map tools", { exact: true });
  const toolbar = page.getByRole("group", { name: "Controls of the map" });
  await expect(tools).toBeVisible();
  await expect(toolbar).toHaveCount(0);
  await tools.tap();
  await expect(toolbar).toBeVisible();
  await tools.tap();
  await page.getByRole("button", { name: "Hide menu", exact: true }).tap();
  await expect(toolbar).toBeVisible();
  await expect(tools).toHaveCount(0);
  await page.getByRole("button", { name: "Show menu", exact: true }).tap();
  await expect(tools).toBeVisible();
  await expect(toolbar).toHaveCount(0);
  await page.getByRole("button", { name: "Show more of this panel" }).tap();
  await expect(
    page.getByRole("button", { name: "Show more of the map" }),
  ).toBeVisible();
  await page
    .locator(".renderer-canvas .maplibregl-canvas")
    .tap({ position: await clearCenter(page) });
  await expect(
    page.getByRole("button", { name: "Show more of this panel" }),
  ).toBeVisible();
  await expect(page.locator("#mesh-inspector-heading")).toHaveText("Attic");
});

test("opens tall-sheet tools by keyboard and returns focus through the disclosures", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openMap(page);
  await page.getByRole("button", { name: "Show more of this panel" }).click();
  const menu = page.getByLabel("Map tools", { exact: true });
  const toolbar = page.getByRole("group", { name: "Controls of the map" });
  await expect(menu).toBeVisible();
  await expect(toolbar).toHaveCount(0);
  const note = page.getByRole("link", { name: /Latest packets:/ });
  expect((await rect(menu)).right + 4).toBeLessThanOrEqual(
    (await rect(note)).x,
  );
  const packet = await rect(note);
  expect(packet.width).toBe(44);
  expect(packet.right).toBeGreaterThanOrEqual(380);
  const map = page.locator(".renderer-canvas .maplibregl-canvas");
  await map.tap({ position: await clearCenter(page), trial: true });
  await expect(page.locator(".maplibregl-ctrl-scale")).toBeVisible();
  await menu.focus();
  await page.keyboard.press("Enter");
  const lines = toolbar.getByLabel("Show traffic lines");
  await lines.focus();
  await page.keyboard.press("Enter");
  const radios = page.getByRole("switch", { name: "Radio lines" });
  await radios.focus();
  await page.keyboard.press("Escape");
  await expect(lines).toBeFocused();
  await expect(radios).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(toolbar).toHaveCount(0);
});

test("keeps the active map filter and its next control visible in a short viewport", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openMap(page);
  await openMapOptions(page);
  const input = page.getByLabel("Radio", { exact: true });
  await input.fill("Meadow");
  await page.setViewportSize({ width: 390, height: 350 });
  await expect(input).toBeFocused();
  await expect(input).toBeVisible();
  await expect(input).toHaveValue("Meadow");
  await page.keyboard.press("Tab");
  const focused = page.locator(".app-panel-content :focus");
  await expect(focused).toBeVisible();
  await expect(focused).toBeInViewport();
});
