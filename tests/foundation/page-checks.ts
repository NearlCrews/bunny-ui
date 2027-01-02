import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";
import type { Identity } from "../../contracts/foundation-client/types.gen";
import { fixtureState } from "./fixture-auth";

/** A capture or an accessibility check of a loading page proves nothing. */
export async function settled(page: Page, scope = "body"): Promise<void> {
  await expect(page.locator(scope).getByText(/^Loading/)).toHaveCount(0);
}

export async function captureReference(
  page: Page,
  folder: string,
  name: string,
  fullPage = true,
): Promise<void> {
  const directory = resolve(fixtureState as string, folder);
  mkdirSync(directory, { recursive: true });
  await settled(page);
  await page.screenshot({
    path: resolve(directory, `${name}.png`),
    fullPage,
  });
}

/**
 * List the page and each box whose content is wider than it, with the elements that stick out.
 * A box that scrolls or clips keeps its overflow out of the document width, so every such box
 * is measured. Only a labeled table region scrolls sideways by design.
 */
export function sidewaysOverflow(page: Page) {
  return page.evaluate(() => {
    const name = (element: Element) =>
      `${element.tagName.toLowerCase()}#${element.id}.${element.getAttribute("class") ?? ""}`;
    const byDesign = (element: HTMLElement) => {
      const { overflowX, textOverflow } = getComputedStyle(element);
      return (
        overflowX === "visible" ||
        textOverflow === "ellipsis" ||
        // Text for screen readers alone is one pixel wide.
        element.clientWidth <= 1 ||
        element.matches(
          // The map cuts its labels at its own edge.
          '.renderer-canvas, input, textarea, select, .table-scroll[role="region"][aria-label][tabindex="0"]',
        )
      );
    };
    return [...document.querySelectorAll<HTMLElement>("html, body *")]
      .filter(
        (element) =>
          // The content of a closed menu has a layout, but nobody sees it.
          element.checkVisibility({ visibilityProperty: true }) &&
          element.scrollWidth > element.clientWidth + 1 &&
          (element === document.documentElement || !byDesign(element)),
      )
      .map((box) => {
        const edge = box.getBoundingClientRect().left + box.clientWidth + 1;
        return {
          box: name(box),
          width: box.clientWidth,
          content: box.scrollWidth,
          outside: [...box.querySelectorAll("*")]
            .filter((element) => element.getBoundingClientRect().right > edge)
            .slice(0, 5)
            .map(name),
        };
      });
  });
}

export async function expectReflow(page: Page): Promise<void> {
  await expect
    .poll(() => sidewaysOverflow(page), { timeout: 5_000 })
    .toEqual([]);
}

/** Check the whole page, or only the part that `scope` selects. */
export async function expectAccessible(
  page: Page,
  scope?: string,
): Promise<void> {
  await settled(page, scope);
  await expectReflow(page);
  await expectNoViolations(page, scope);
}

/** With text of twice the size, a page still fits a wide and a narrow window. */
export async function expectLargeText(page: Page): Promise<void> {
  const style = await page.addStyleTag({
    content: "html { font-size: 200% !important; }",
  });
  for (const size of [
    { width: 1280, height: 800 },
    { width: 320, height: 640 },
  ]) {
    await page.setViewportSize(size);
    await expectAccessible(page);
  }
  await style.evaluate((item) => (item as HTMLStyleElement).remove());
}

/** For a page that shows a loading state on purpose. */
export async function expectNoViolations(
  page: Page,
  scope?: string,
): Promise<void> {
  const builder = new AxeBuilder({ page }).withTags([
    "wcag2a",
    "wcag2aa",
    "wcag21a",
    "wcag21aa",
    "wcag22a",
    "wcag22aa",
  ]);
  if (scope) builder.include(scope);
  const { violations } = await builder.analyze();
  expect(
    violations.map(({ id, nodes }) => ({
      id,
      targets: nodes.map((node) => node.target),
    })),
  ).toEqual([]);
}

/**
 * Count the content and choices of the current page. The back link, panel size and visibility
 * controls, and collection notice belong to the shell. Names and messages that people wrote
 * and the rows of a list that grows with the mesh or with use are excluded.
 */
export function screenCounts(page: Page) {
  return page.locator("#main").evaluate((main) => {
    const shown = (item: Element) =>
      item.checkVisibility({ visibilityProperty: true }) &&
      !item.closest(
        [
          ".app-panel-back, .app-panel-handle, .app-panel-toggle, .connection-notice, .sr-only, .skip-link, bdi",
          // A wide window shows the list beside a conversation. Its own screen checks it.
          ".has-thread > .messages-list",
          ".radio-rows, .messages-row, .messages-items, .request-rows, .link-row-static, .rule-activity-list",
          ...[
            "Your alerts",
            "Your rules",
            "Connections",
            "API keys",
            "Channel passwords",
            "Phone connections",
            "Needs a look",
          ].map((list) => `[aria-label="${list}"]`),
        ].join(),
      );
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    const words: string[] = [];
    while (walker.nextNode()) {
      const { parentElement, textContent } = walker.currentNode;
      if (
        parentElement &&
        shown(parentElement) &&
        !parentElement.closest("option")
      )
        words.push(...(textContent?.match(/[\p{L}\p{N}][^\s]*/gu) ?? []));
    }
    const controls = [
      ...main.querySelectorAll(
        "a[href], button, input, select, summary, textarea",
      ),
    ].filter((item) => shown(item) && !item.matches(".rule-duration > select"));
    return {
      words: words.length,
      text: words.join(" "),
      controls: controls.length,
      controlNames: controls
        .map((item) => item.textContent?.trim() || item.id || item.tagName)
        .join(", "),
      primary: [...main.querySelectorAll(".button-primary")].filter(shown)
        .length,
    };
  });
}

/** The limits of the screen check, with the advanced section closed. */
export async function expectSimple(
  page: Page,
  limits = { words: 70, controls: 12 },
): Promise<void> {
  const count = await screenCounts(page);
  expect.soft(count.words, count.text).toBeLessThanOrEqual(limits.words);
  expect
    .soft(count.controls, `controls: ${count.controlNames}`)
    .toBeLessThanOrEqual(limits.controls);
  expect.soft(count.primary, "main actions").toBeLessThanOrEqual(1);
}

/**
 * What a page may not have in any window: a hint in place of a label, a collapsed section inside
 * another one or without a word about its content, a field after the button that finishes its form,
 * and fields of one form with different edges or heights. Fields can share a row.
 */
export async function expectTidy(page: Page): Promise<void> {
  const found = await page.locator("#main").evaluate((main) => {
    const problems = [
      // The field of a conversation shows its own label until a person writes.
      ...main.querySelectorAll(
        "details details, [placeholder]:not(.messages-input)",
      ),
    ].map((item) => `${item.tagName} ${item.className}`);
    for (const label of main.querySelectorAll("details.advanced > summary"))
      if (label.textContent?.trim() === "Advanced")
        problems.push("an advanced section that does not say what is inside");
    for (const form of main.querySelectorAll("form")) {
      const finish = [...form.querySelectorAll("[type=submit]")].at(-1);
      for (const field of form.querySelectorAll("input, select, textarea"))
        if (
          finish &&
          finish.compareDocumentPosition(field) &
            Node.DOCUMENT_POSITION_FOLLOWING
        )
          problems.push(`field ${field.id} after the button of its form`);
      const fields = [
        ...form.querySelectorAll(
          "select, input:not([type=checkbox], [type=radio], [type=range])",
        ),
      ]
        .filter(
          (item) =>
            item.checkVisibility({ visibilityProperty: true }) &&
            !item.matches(".sr-only"),
        )
        .map((item) => ({ id: item.id, box: item.getBoundingClientRect() }));
      const heights = new Set(fields.map(({ box }) => Math.round(box.height)));
      if (heights.size > 1)
        problems.push(`heights ${[...heights]} in ${form.className}`);
      const first = fields.filter(
        ({ box }) =>
          !fields.some(
            (other) =>
              other.box.left < box.left - 1 &&
              other.box.top < box.bottom &&
              other.box.bottom > box.top,
          ),
      );
      const edges = new Set(first.map(({ box }) => Math.round(box.left)));
      if (edges.size > 1)
        problems.push(
          `edges ${first.map(({ id }) => id)} in ${form.className}`,
        );
    }
    return problems;
  });
  expect.soft(found).toEqual([]);
}

export async function withPermissions(
  page: Page,
  permissions: string[],
): Promise<void> {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({ response, json: { ...identity, permissions } });
  });
}

/** Reach a control with the Tab key alone, as a person without a mouse does. */
export async function tabTo(
  target: Locator,
  key: "Tab" | "Shift+Tab" = "Tab",
): Promise<void> {
  const isFocused = () =>
    target.evaluate((item) => item === document.activeElement);
  for (let step = 0; step < 60 && !(await isFocused()); step += 1)
    await target.page().keyboard.press(key);
  await expect(target).toBeFocused();
}
