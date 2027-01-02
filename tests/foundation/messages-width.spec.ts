import { expect, type Page, test } from "@playwright/test";
import { renewedSignIn, signInFixture } from "./fixture-auth";
import { CHANNEL, MessageService } from "./messages-mock";
import { expectAccessible, settled } from "./page-checks";

const signIn = renewedSignIn();
const NORMAL = 760;

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
});

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await new MessageService().install(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/messages/${CHANNEL}`);
  await settled(page);
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const handle = (page: Page) =>
  page.getByRole("separator", { name: "Width of the message panel" });
const width = (page: Page, selector: string) =>
  page.locator(selector).evaluate((item) => item.getBoundingClientRect().width);
const panel = (page: Page) => width(page, ".app-panel");

test("keys change the width of the message panel, and this browser keeps it", async ({
  page,
}) => {
  await expectAccessible(page);
  expect(await panel(page)).toBe(NORMAL);
  await handle(page).focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  expect(await panel(page)).toBe(NORMAL + 64);
  await expect(handle(page)).toHaveAttribute("aria-valuenow", "824");
  await page.keyboard.press("ArrowLeft");
  expect(await panel(page)).toBe(NORMAL + 32);

  await page.reload();
  // The width comes with the code of the message page.
  await expect.poll(() => panel(page)).toBe(NORMAL + 32);
  // Another wide page keeps its width.
  await page.goto("/rules");
  await settled(page);
  await expect(page.locator(".app-panel-wide")).toBeVisible();
  expect(await panel(page)).toBe(NORMAL);

  await page.goto(`/messages/${CHANNEL}`);
  await settled(page);
  await handle(page).focus();
  // The map keeps 20rem at the largest width.
  await page.keyboard.press("End");
  expect(await panel(page)).toBe(1440 - 320 - 18);
  await page.keyboard.press("ArrowRight");
  expect(await panel(page)).toBe(1440 - 320 - 18);
  await page.setViewportSize({ width: 1240, height: 900 });
  await expect.poll(() => panel(page)).toBe(1240 - 320 - 18);
  await page.setViewportSize({ width: 1100, height: 900 });
  await expect(handle(page)).toBeHidden();
  expect(await panel(page)).toBe(NORMAL);
  await page.setViewportSize({ width: 1440, height: 900 });
  await handle(page).focus();
  await page.keyboard.press("Home");
  await expect.poll(() => panel(page)).toBe(NORMAL);
});

test("a click switches between the two ends, and a double click goes back", async ({
  page,
}) => {
  await handle(page).click();
  expect(await panel(page)).toBe(1102);
  await page.waitForTimeout(600);
  await handle(page).click();
  expect(await panel(page)).toBe(NORMAL);
  await page.waitForTimeout(600);
  await handle(page).click();
  await page.waitForTimeout(600);
  await handle(page).dblclick();
  expect(await panel(page)).toBe(NORMAL);
});

test("a drag moves only the panel, and the map follows once at the end", async ({
  page,
}) => {
  const clear = () => width(page, ".renderer-clear");
  const before = await clear();
  await page.evaluate(() => {
    const seen: number[] = [];
    Object.assign(window, { seen });
    const target = document.querySelector(".renderer-clear");
    if (target)
      new ResizeObserver(([entry]) => {
        if (entry) seen.push(entry.contentRect.width);
      }).observe(target);
  });
  const box = await handle(page).boundingBox();
  if (!box) throw new Error("The handle has no place.");
  const [x, y] = [box.x + 5, box.y + 40];
  await page.mouse.move(x, y);
  await page.mouse.down();
  for (const step of [40, 90, 150]) {
    await page.mouse.move(x + step, y);
    await expect.poll(() => panel(page)).toBe(NORMAL + step);
    expect(await clear()).toBe(before);
  }
  await page.mouse.up();
  await expect.poll(clear).toBe(before - 150);
  expect(await panel(page)).toBe(NORMAL + 150);
  // The first value is the one at the start of watching.
  expect(
    await page.evaluate(() => (window as unknown as { seen: number[] }).seen),
  ).toEqual([before, before - 150]);
  // The release of a drag is no click.
  await page.waitForTimeout(300);
  expect(await panel(page)).toBe(NORMAL + 150);
});

test("the handle leaves the scroll bar free", async ({ page }) => {
  const box = await handle(page).boundingBox();
  const list = await page.locator(".messages-scroll").boundingBox();
  if (!box || !list) throw new Error("The handle or the list has no place.");
  expect(list.x + list.width - box.x).toBeLessThanOrEqual(5);
  expect(box.width).toBeGreaterThanOrEqual(24);
});
