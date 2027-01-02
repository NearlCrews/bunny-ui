import { expect, type Page, test } from "@playwright/test";
import { renewedSignIn } from "./fixture-auth";
import {
  CHANNEL,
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
