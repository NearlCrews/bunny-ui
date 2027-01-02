import { expect, type Locator, type Page, test } from "@playwright/test";
import { renewedSignIn } from "./fixture-auth";
import {
  CHANNEL,
  DIRECT,
  delivery,
  MessageService,
  message,
  radio,
  ridge,
  valley,
} from "./messages-mock";
import { expectAccessible, settled } from "./page-checks";

const signIn = renewedSignIn();
const heard = message(1).receptions.map((item) => ({ ...item, hops_away: 0 }));
const reception = (changes: Partial<(typeof heard)[number]>) =>
  heard.map((item) => ({ ...item, ...changes }));

async function open(page: Page, service: MessageService): Promise<void> {
  await service.install(page);
  await page.goto(`/messages/${CHANNEL}`);
  await expect(page.locator(".message").first()).toBeVisible();
  await settled(page);
}
const row = (page: Page, sequence: number) =>
  page.locator(`#msg-message-${sequence}`);

test.beforeEach(({ context, request }) => signIn(context, request));
test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" }));

test("shows a signal only where a radio measured one", async ({ page }) => {
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { receptions: reception({ snr_db: -6 }) }),
    message(2, { receptions: reception({ snr_db: -11, hops_away: 2 }) }),
    message(3, { receptions: reception({ snr_db: 7, via_mqtt: true }) }),
    message(4, { receptions: reception({ ingest_class: "cached" }) }),
    message(5, {
      receptions: [
        ...reception({ source_id: "a", snr_db: 9, hops_away: 3 }),
        ...reception({ source_id: "b", snr_db: -17 }),
      ],
    }),
  ];
  await open(page, service);
  const line = (sequence: number) =>
    row(page, sequence).locator(".message-time");
  const bars = (sequence: number) =>
    row(page, sequence).locator(".message-bars");

  await expect(line(1)).toContainText("−6 dB · direct ·");
  await expect(bars(1)).toHaveAttribute("data-strength", "good");
  await expect(bars(1)).toHaveAttribute("aria-hidden", "true");

  // The strength of a relayed message belongs to the last radio on its way.
  await expect(line(2)).toContainText(
    "2 hops · −11 dB from the last radio that passed it on ·",
  );
  await expect(line(2).locator(".sr-only")).toHaveCount(1);

  await expect(line(3)).toContainText("MQTT ·");
  await expect(line(3)).not.toContainText("dB");
  await expect(bars(3)).toHaveCount(0);
  await expect(line(4)).not.toContainText(/dB|direct|MQTT/);
  await expect(bars(4)).toHaveCount(0);

  await expect(line(5)).toContainText("−17 dB · direct ·");
  await expect(bars(5)).toHaveAttribute("data-strength", "faint");

  await row(page, 2).hover();
  await row(page, 2).getByRole("button", { name: "Details" }).click();
  await expect(
    row(page, 2).getByRole("list", { name: "Heard by" }),
  ).toContainText("from the last radio that passed it on");
});

test("gives each radio a circle, and marks what is for this person", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { sender: { ...ridge, short_name: "RIDG" } }),
    message(2, { sender: { ...ridge, short_name: "RIDG" } }),
    message(3, { sender: valley, to_you: true }),
    message(4, {
      sender: radio,
      outgoing: true,
      origin: "web",
      receptions: [],
      delivery: delivery({ state: "refused", reason: "radio_busy" }),
    }),
    message(9, { sender: { ...ridge, short_name: "🦆" } }),
  ];
  await open(page, service);
  const circle = (sequence: number) =>
    row(page, sequence).locator(".message-mark");
  await expect(circle(1)).toHaveText("RIDG");
  await expect(circle(1)).toHaveAttribute("aria-hidden", "true");
  // The second message in a row shares the circle and the name of the first one.
  await expect(circle(2)).toHaveCount(0);
  await expect(circle(3)).toHaveText("FV");
  await expect(circle(4)).toHaveCount(0);
  await expect(circle(9)).toHaveText("🦆");
  const tone = await circle(1).getAttribute("data-tone");
  await expect(circle(9)).toHaveAttribute("data-tone", tone ?? "");
  for (const sequence of [1, 3, 9]) {
    const fits = await circle(sequence).evaluate(
      (element) =>
        element.scrollWidth <= element.clientWidth &&
        element.clientWidth === element.clientHeight,
    );
    expect(fits).toBe(true);
  }

  const mark = (sequence: number) =>
    row(page, sequence)
      .locator(".message-bubble")
      .evaluate((element) => getComputedStyle(element).boxShadow);
  expect(await mark(3)).toContain("inset");
  expect(await mark(1)).toBe("none");
  await expect(row(page, 3)).toContainText("To you");
  await expect(row(page, 1)).not.toContainText("To you");

  // A message that did not leave says so, and not only by color.
  await expect(row(page, 4).locator(".message-time")).toContainText(
    "Not sent ·",
  );
  await expect(
    row(page, 4).getByRole("button", { name: "Edit and send again" }),
  ).toBeVisible();
  await expectAccessible(page);
});

test("keeps long text inside the list at every width", async ({ page }) => {
  const prose = "Water is over the lower crossing and rises slowly. ".repeat(6);
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { text: prose }),
    message(2, { sender: valley, text: "w".repeat(200) }),
    message(3, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: prose,
      receptions: [],
      delivery: delivery({ state: "no_confirmation" }),
      answers_packet: true,
      reply_to: "message-1",
    }),
  ];
  await open(page, service);
  const measure = () =>
    page.locator(".messages-scroll").evaluate((list) => {
      const text = list.querySelector<HTMLElement>(".message-text");
      const height = Number.parseFloat(
        text ? getComputedStyle(text).lineHeight : "",
      );
      return {
        overflow: list.scrollWidth - list.clientWidth,
        letters:
          (text?.textContent?.length ?? 0) /
          Math.round((text?.offsetHeight ?? 0) / height),
      };
    });
  // 720 by 450 is what a window of 1440 by 900 has left at 200 percent.
  for (const [width, height] of [
    [320, 700],
    [390, 844],
    [720, 450],
    [1440, 900],
  ] as const) {
    await page.setViewportSize({ width, height });
    await expect(page.locator(".message-text").first()).toBeVisible();
    expect((await measure()).overflow).toBe(0);
  }

  // Also the widest panel has lines that the eye can follow.
  await page.setViewportSize({ width: 1920, height: 1000 });
  const handle = page.getByRole("separator", {
    name: "Width of the message panel",
  });
  await handle.focus();
  await page.keyboard.press("End");
  await expect
    .poll(() =>
      page
        .locator(".messages-scroll")
        .evaluate((element) => element.clientWidth),
    )
    .toBeGreaterThan(800);
  const { overflow, letters } = await measure();
  expect(overflow).toBe(0);
  expect(letters).toBeLessThanOrEqual(72);
  expect(letters).toBeGreaterThan(45);
});

for (const height of [70, 150]) {
  test(`still reaches the newest message when ${height} pixels above the list are taken`, async ({
    page,
  }) => {
    const service = new MessageService();
    await service.install(page);
    // The room goes away before the page hears of its own first movement.
    await page.addInitScript((size) => {
      const shrink = (event: Event) => {
        const list = event.target;
        if (!(list instanceof Element) || !list.matches(".messages-scroll"))
          return;
        window.removeEventListener("scroll", shrink, true);
        const notice = document.createElement("div");
        notice.style.flex = `0 0 ${size}px`;
        list.before(notice);
      };
      window.addEventListener("scroll", shrink, true);
    }, height);
    await page.goto(`/messages/${CHANNEL}`);
    await expect(row(page, 60)).toBeInViewport({ ratio: 1 });
    await expect
      .poll(() =>
        service.writes
          .filter((write) => write.call === "read")
          .map((write) => write.body),
      )
      .toEqual([{ sequence: 60 }]);
  });
}

for (const viewport of [
  { width: 1440, height: 1000 },
  { width: 390, height: 844 },
  { width: 320, height: 700 },
]) {
  test(`keeps the way to replies and to the end over the list at ${viewport.width} pixels`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    const service = new MessageService();
    // An unread message in another conversation, and two replies that wait here.
    service.update(CHANNEL, {
      unread: 0,
      read_sequence: 60,
      replies_to_you: {
        count: 2,
        next_id: "message-36",
        next_sequence: 36,
        reviewed_sequence: 0,
      },
    });
    service.update(DIRECT, { unread: 1 });
    await open(page, service);
    const list = page.locator(".messages-scroll");
    const replies = page.getByRole("button", { name: "2 replies to you" });
    const newest = page.getByRole("button", { name: "Go to newest" });
    const box = async (target: Locator) => {
      const found = await target.boundingBox();
      if (!found) throw new Error("This element has no place on the page.");
      return { ...found, end: found.y + found.height };
    };

    // At the end, nothing covers the last message, and the round button is gone.
    await expect(replies).toBeVisible();
    await expect(newest).toHaveCount(0);
    expect((await box(row(page, 60))).end).toBeLessThanOrEqual(
      (await box(replies)).y,
    );
    const height = (await box(list)).height;

    await list.evaluate((element) => {
      element.scrollTop = 0;
    });
    await expect(newest).toBeVisible();
    const [left, right, room] = [
      await box(replies),
      await box(newest),
      await box(list),
    ];
    expect(room.height).toBe(height);
    expect(Math.abs(left.y - right.y)).toBeLessThan(1);
    expect(left.x + left.width).toBeLessThanOrEqual(right.x);
    expect(right.end).toBeLessThan(room.end);

    // The title and its buttons share one row.
    const title = await box(page.locator("h1#page-heading"));
    const next = await box(
      page.getByRole("button", { name: "Next unread", exact: true }),
    );
    expect(next.y).toBeLessThan(title.end);
    expect(next.end).toBeGreaterThan(title.y);
    expect(next.x + next.width).toBeLessThanOrEqual(viewport.width);
    await expectAccessible(page);

    await newest.click();
    await expect(newest).toHaveCount(0);
    await expect
      .poll(async () => (await box(row(page, 60))).end)
      .toBeLessThanOrEqual((await box(replies)).y);
    await expect(list).toBeFocused();
  });
}

test("keeps the button for the actions on the time line of a phone", async ({
  page,
}) => {
  const service = new MessageService();
  const answers = Array.from({ length: 12 }, (_, index) =>
    message(index + 10, {
      sender: valley,
      answers_packet: true,
      reply_to: "message-1",
    }),
  );
  service.messages[CHANNEL] = [
    message(1, { receptions: reception({ snr_db: -11.25, hops_away: 2 }) }),
    message(2, { receptions: reception({ snr_db: -6 }) }),
    message(3, {
      sender: radio,
      outgoing: true,
      origin: "web",
      receptions: [],
      delivery: delivery({ state: "no_confirmation" }),
    }),
    message(4, {
      sender: valley,
      answers_packet: true,
      reply_to: "message-2",
    }),
    ...answers,
  ];
  await open(page, service);
  for (const width of [320, 360, 390, 430]) {
    await page.setViewportSize({ width, height: 844 });
    const lines = await page.locator(".message-meta").evaluateAll((items) =>
      items.map((item) => {
        const box = (selector: string) =>
          (item.querySelector(selector) ?? item).getBoundingClientRect();
        const text = box(".message-info");
        const more = box(".message-more-trigger");
        return {
          beside: more.left >= text.right,
          level: more.top < text.bottom && more.bottom > text.top,
          inside: more.right <= document.documentElement.clientWidth,
          size: Math.min(more.width, more.height) >= 44,
          // Nothing wraps that has room.
          whole:
            !item.closest(".message-own") || box(".message-time").height < 30,
        };
      }),
    );
    expect(lines).toHaveLength(16);
    for (const line of lines)
      expect(line).toEqual({
        beside: true,
        level: true,
        inside: true,
        size: true,
        whole: true,
      });
    const list = page.locator(".messages-scroll");
    expect(
      await list.evaluate((item) => item.scrollWidth - item.clientWidth),
    ).toBe(0);
  }
  await expect(
    page.getByRole("button", { name: "12 replies", exact: true }),
  ).toBeVisible();
});
