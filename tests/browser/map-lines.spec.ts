import { expect, type Page, test } from "@playwright/test";
import type { ViteDevServer } from "vite";
import { openFixture, serveFixture } from "./fixture-page";
import type {} from "./map-lines-fixture";

let server: ViteDevServer;
test.beforeAll(async () => {
  server = await serveFixture("map-lines");
});
test.afterAll(async () => server?.close());
test.use({ viewport: { width: 1200, height: 760 } });

const RADIO = ["faint", "unknown", "good", "strong", "traced"];

async function open(page: Page, theme = "light"): Promise<void> {
  await openFixture(page, server, "map-lines", theme);
  await page.waitForFunction(() => Boolean(window.lines));
}

/** The middle length of the painted and of the clear parts of a line, in CSS pixels. */
async function pattern(page: Page, id: string) {
  const parts = await page.evaluate((id) => window.lines.parts(id), id);
  const middle = (painted: boolean): number => {
    const lengths = parts
      .filter((part) => part.painted === painted)
      .map(({ length }) => length)
      .sort((a, b) => a - b);
    return lengths[lengths.length >> 1] ?? 0;
  };
  return { painted: middle(true), clear: middle(false) };
}

for (const theme of ["light", "dark"])
  for (const deviceScaleFactor of [1, 3])
    test.describe(`${theme} theme at ${deviceScaleFactor} device pixels`, () => {
      test.use({ deviceScaleFactor });

      test("one layer draws solid, dashed, and dotted lines at every zoom", async ({
        page,
      }) => {
        await open(page, theme);
        for (const zoom of [8, 9.5, 10, 11, 12.75, 16]) {
          await page.evaluate((zoom) => window.lines.lay(zoom), zoom);
          // The library stretches a pattern until the next whole zoom.
          const stretch = 2 ** (zoom % 1);
          for (const kind of RADIO) {
            const at = `${kind} at zoom ${zoom}`;
            const own = await pattern(page, `own-${kind}`);
            expect.soft(own.clear, `own ${at}`).toBe(0);
            const other = await pattern(page, `other-${kind}`);
            expect
              .soft(other.painted / stretch, `other ${at}`)
              .toBeGreaterThan(7);
            expect
              .soft(other.painted / stretch, `other ${at}`)
              .toBeLessThan(13);
            expect
              .soft(other.clear / stretch, `other ${at}`)
              .toBeGreaterThan(3.5);
            const opened = await pattern(page, `opened-${kind}`);
            expect
              .soft(opened.painted / stretch, `opened ${at}`)
              .toBeGreaterThan(15);
            expect
              .soft(opened.painted / stretch, `opened ${at}`)
              .toBeLessThan(24);
            expect
              .soft(opened.clear / stretch, `opened ${at}`)
              .toBeGreaterThan(4);
          }
          for (const owner of ["own", "opened", "other"]) {
            const at = `${owner} dots at zoom ${zoom}`;
            const dots = await pattern(page, `${owner}-mqtt`);
            expect.soft(dots.painted / stretch, at).toBeGreaterThan(1);
            expect.soft(dots.painted / stretch, at).toBeLessThan(5);
            expect.soft(dots.clear / stretch, at).toBeGreaterThan(1);
            expect.soft(dots.clear / stretch, at).toBeLessThan(5.5);
          }
        }
      });
    });

test("a press in a gap of a dashed or dotted line opens the line", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.lines.lay(11));
  for (const id of ["opened-good", "other-faint", "own-mqtt", "opened-faint"]) {
    const parts = await page.evaluate((id) => window.lines.parts(id), id);
    const gaps = parts.filter(({ painted }) => !painted);
    const gap = gaps[gaps.length >> 1];
    if (!gap) throw new Error(`The line has no gap: ${id}`);
    await page.mouse.click(gap.x, gap.y);
    await expect
      .poll(() => page.evaluate(() => window.lines.picked()))
      .toBe(id);
  }
  await page.mouse.click(600, 90);
  await expect
    .poll(() => page.evaluate(() => window.lines.picked()))
    .toBe("nothing");
});

test.describe("forced colors", () => {
  test.use({ contextOptions: { forcedColors: "active" } });

  test("every line has the system color, and the patterns stay", async ({
    page,
  }) => {
    await open(page);
    await page.evaluate(() => window.lines.lay(11));
    const colors = await page.evaluate(() =>
      ["other", "opened", "own"].map((owner) =>
        JSON.stringify(
          window.lines.map.getPaintProperty(`ht-line-${owner}`, "line-color"),
        ),
      ),
    );
    expect(new Set(colors).size).toBe(1);
    expect((await pattern(page, "own-good")).clear).toBe(0);
    const other = await pattern(page, "other-good");
    const opened = await pattern(page, "opened-good");
    expect(other.painted).toBeGreaterThan(7);
    expect(opened.painted).toBeGreaterThan(1.6 * other.painted);
  });
});
