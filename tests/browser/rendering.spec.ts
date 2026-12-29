import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { expectRendererResources, recordGraphics } from "./renderer-resources";

test.beforeEach(async ({ context }) => {
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === "127.0.0.1" || url.protocol === "blob:") {
      await route.continue();
    } else {
      throw new Error(`Fixture attempted an external request: ${url.origin}`);
    }
  });
});

test("both renderers draw WebGL2 frames and preserve keyboard selection", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await recordGraphics(page);
  await page.goto("/");
  const surface = page.getByTestId("renderer-surface");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await expect(surface).toHaveAttribute("data-webgl2", "true");
  await expect(surface).toHaveAttribute("data-node-count", "5000");
  await expect(surface).toHaveAttribute("data-link-count", "10000");
  await expect
    .poll(() =>
      page
        .workers()
        .some((worker) =>
          /\/assets\/maplibre-gl-worker-[^/]+\.js$/.test(worker.url()),
        ),
    )
    .toBe(true);
  const select = page.getByRole("button", {
    name: "Select Field 0001",
    exact: true,
  });
  await select.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("node-inspector")).toContainText("Field 0001");
  for (const [mode, shown] of [
    ["Topology", "topology"],
    ["Map", "map"],
    ["Topology", "topology"],
    ["Map", "map"],
  ] as const) {
    await page.getByRole("radio", { name: mode, exact: true }).check();
    await expect(surface).toHaveAttribute("data-renderer", shown);
    await expect(surface).toHaveAttribute("data-ready", "true");
    // This example computes its layout without a worker.
    await expectRendererResources(page, shown, 0);
    await expect(surface).toHaveAttribute("data-webgl2", "true");
    await expect(page.getByTestId("node-inspector")).toContainText(
      "Field 0001",
    );
  }
  for (const mode of ["Map", "Topology"]) {
    await page.getByRole("radio", { name: mode, exact: true }).check();
    await expect(surface).toHaveAttribute("data-ready", "true");
    await expect(surface).toHaveAttribute("data-visible-link-count", "4");
    const before = Number(await surface.getAttribute("data-rendered-revision"));
    await page.getByRole("checkbox", { name: "Show all links" }).check();
    await expect
      .poll(async () =>
        Number(await surface.getAttribute("data-rendered-revision")),
      )
      .toBeGreaterThan(before);
    await expect(surface).toHaveAttribute("data-visible-link-count", "10000");
    await expect(surface).toHaveAttribute("data-ready", "true");
    await page.getByRole("checkbox", { name: "Show all links" }).uncheck();
    await expect(surface).toHaveAttribute("data-visible-link-count", "4");
  }
  expect(errors).toEqual([]);
});

test("desktop and compact layouts pass accessibility and reflow checks", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    const accessibility = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(accessibility.violations).toEqual([]);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await expect(page.getByLabel("Find a node or protocol")).toBeVisible();
  }
});

test("WebGL failure preserves the structured node alternative", async ({
  page,
}) => {
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.getContext = () => null;
  });
  await page.goto("/");
  for (const mode of ["Map", "Topology"]) {
    await page.getByRole("radio", { name: mode, exact: true }).check();
    await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
      "data-phase",
      "failed",
    );
    await page.getByLabel("Find a node or protocol").fill("Field 0001");
    await page
      .getByRole("button", { name: "Select Field 0001", exact: true })
      .click();
    await expect(page.getByTestId("node-inspector")).toContainText(
      "Field 0001",
    );
  }
});
