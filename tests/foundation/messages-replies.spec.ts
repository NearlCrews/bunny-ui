import { expect, type Page, test } from "@playwright/test";
import { renewedSignIn, signInFixture } from "./fixture-auth";
import {
  CHANNEL,
  MessageService,
  message,
  radio,
  valley,
} from "./messages-mock";
import { expectAccessible, settled } from "./page-checks";

const signIn = renewedSignIn();

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
});

test.beforeEach(async ({ context, request }) => {
  await signIn(context, request);
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const own = (sequence: number) =>
  message(sequence, {
    sender: radio,
    outgoing: true,
    receptions: [],
    text: `Own question ${sequence}`,
  });
const reply = (sequence: number, to: number) =>
  message(sequence, {
    sender: valley,
    answers_packet: true,
    reply_to: `message-${to}`,
    text: `Answer ${sequence}`,
  });

/** A long conversation with answers at these places. All messages are read. */
async function open(page: Page, answers: readonly number[]) {
  const service = new MessageService();
  service.messages[CHANNEL] = Array.from({ length: 140 }, (_, index) => {
    const sequence = index + 1;
    if (sequence === 5) return own(sequence);
    return answers.includes(sequence) ? reply(sequence, 5) : message(sequence);
  });
  service.update(CHANNEL, { unread: 0, read_sequence: 140 });
  service.reviewed[CHANNEL] = 0;
  await service.install(page);
  await page.goto(`/messages/${CHANNEL}`);
  await settled(page);
  const reviewed = () =>
    service.writes
      .map(
        ({ body }) =>
          (body as { reviewed_sequence?: number }).reviewed_sequence,
      )
      .filter(Boolean);
  return { service, reviewed };
}

const button = (page: Page, text: string) =>
  page.getByRole("button", { name: text, exact: true });

test("each press shows the oldest reply that waits, and the last one takes the focus", async ({
  page,
}) => {
  const { reviewed } = await open(page, [20, 60]);
  await expect(button(page, "2 replies to you")).toBeVisible();
  await expectAccessible(page);

  await button(page, "2 replies to you").click();
  await expect(page.locator("#msg-message-20")).toBeFocused();
  await expect(page.locator("#msg-message-20")).toBeInViewport({ ratio: 0.9 });
  await expect(button(page, "1 reply to you")).toBeVisible();

  await button(page, "1 reply to you").press("Enter");
  await expect(page.locator("#msg-message-60")).toBeFocused();
  await expect(page.locator("#msg-message-60")).toBeInViewport({ ratio: 0.9 });
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
  await expect(page.locator("#msg-message-60")).toBeFocused();
  expect(reviewed()).toEqual([20, 60]);
  // Nothing waits after a reload either.
  await page.reload();
  await settled(page);
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
});

test("a reply that stays on the screen counts as reviewed, in order from the oldest", async ({
  page,
}) => {
  const { reviewed } = await open(page, [20, 138, 139]);
  // The two newest replies are on the screen, but an older one waits before them.
  await expect(page.locator("#msg-message-139")).toBeInViewport();
  await expect(button(page, "3 replies to you")).toBeVisible();
  await page.waitForTimeout(1500);
  expect(reviewed()).toEqual([]);

  await button(page, "3 replies to you").click();
  await expect(button(page, "2 replies to you")).toBeVisible();
  await page.getByRole("button", { name: "Go to newest" }).click();
  await expect(page.locator("#msg-message-139")).toBeInViewport();
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
  expect(reviewed()).toEqual([20, 138, 139]);
});

test("a reply that another session reviewed does not count the next one as seen", async ({
  page,
}) => {
  const { service, reviewed } = await open(page, [20, 60]);
  await expect(button(page, "2 replies to you")).toBeVisible();
  // This page still waits for the first reply.
  service.reviewed[CHANNEL] = 20;
  await button(page, "2 replies to you").click();
  await expect(page.locator("#msg-message-20")).toBeFocused();
  await expect(button(page, "1 reply to you")).toBeVisible();
  await page.waitForTimeout(1500);
  expect(reviewed()).not.toContain(60);
  await button(page, "1 reply to you").click();
  await expect(page.locator("#msg-message-60")).toBeFocused();
});

test("the end of an older part stays clear of the button to the newest message", async ({
  page,
}) => {
  await open(page, [20]);
  // The part around the reply has newer messages after it, also at its end.
  await button(page, "1 reply to you").click();
  await expect(page.locator("#msg-message-20")).toBeFocused();
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
  await page.locator(".messages-scroll").evaluate((element) => {
    element.scrollTop = element.scrollHeight;
  });
  const last = await button(page, "Newer messages").boundingBox();
  const newest = await button(page, "Go to newest").boundingBox();
  if (!last || !newest) throw new Error("A button has no place on the page.");
  expect(last.y + last.height).toBeLessThanOrEqual(newest.y);
});

test("replies of a read conversation can be marked as read together", async ({
  page,
}) => {
  const { service } = await open(page, [20, 60]);
  const markAll = button(page, "Mark all read");
  await expect(markAll).toHaveCount(0);
  await page.locator("[data-filter=foryou]").click();
  await expect(button(page, "2 replies to you")).toBeVisible();
  await markAll.click();
  await expect(markAll).toHaveCount(0);
  await expect(page.locator("[data-filter=foryou]")).toHaveText("For you");
  expect(service.writes.at(-1)?.call).toBe("mark all read");
});

test("a reply that is gone gives its place to the next one", async ({
  page,
}) => {
  const { service, reviewed } = await open(page, [20, 60]);
  await expect(button(page, "2 replies to you")).toBeVisible();
  service.messages[CHANNEL] = (service.messages[CHANNEL] ?? []).filter(
    ({ sequence }) => sequence !== 20,
  );
  await button(page, "2 replies to you").click();
  await expect(page.locator("#msg-message-60")).toBeFocused();
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(reviewed()).toEqual([20, 60]);
});

test("Mark read also reviews the replies, and the list counts them for you", async ({
  page,
}) => {
  const { service, reviewed } = await open(page, [20, 60]);
  const filter = page.locator('[data-filter="foryou"]');
  await expect(filter).toHaveText("For you 2");
  await filter.click();
  const row = page.locator(".messages-row").first();
  await expect(row).toContainText("2 replies to you");
  service.update(CHANNEL, { unread: 3, read_sequence: 130 });
  await page.reload();
  await settled(page);
  await page.getByRole("button", { name: "Mark read", exact: true }).click();
  await expect(page.getByRole("button", { name: /to you$/ })).toHaveCount(0);
  await expect(page.locator('[data-filter="foryou"]')).toHaveText("For you");
  expect(reviewed()).toEqual([140]);
});
