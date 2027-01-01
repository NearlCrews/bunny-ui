import { expect, type Page, test } from "@playwright/test";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  CHANNEL,
  DIRECT,
  MessageService,
  message,
  valley,
} from "./messages-mock";
import { expectAccessible } from "./page-checks";

const signIn = renewedSignIn();

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== fixtureMetadata.origin && url.protocol !== "blob:")
      await route.abort();
    else await route.continue();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });
const composer = (page: Page) =>
  page.getByRole("textbox", { name: /^Message / });
const history = (page: Page) =>
  page.getByRole("region", { name: "Message history" });

async function openConversation(
  page: Page,
  service: MessageService,
  id = CHANNEL,
): Promise<void> {
  await service.install(page);
  await page.goto(`/messages/${id}`);
  await expect(history(page)).toBeVisible();
}

test("grows composer without moving page, normalizes pasted CRLF and tabs, and truncates compound emoji safely", async ({
  page,
}) => {
  const service = new MessageService();
  await openConversation(page, service, CHANNEL);

  const panel = page.locator(".app-panel-content");
  const lowerEdge = async (): Promise<number> => {
    const box = await composer(page).boundingBox();
    return Math.round((box?.y ?? 0) + (box?.height ?? 0));
  };
  await composer(page).click();
  const initialEdge = await lowerEdge();
  const initialHeight = (await composer(page).boundingBox())?.height ?? 0;

  // Paste text with CRLF, CR, and tabs, and confirm normalization + growth without moving the page.
  await composer(page).fill(
    "Line one\r\nLine two\rLine\tthree\r\nLine four\r\nLine five",
  );
  await expect(composer(page)).toHaveValue(
    "Line one\nLine two\nLine three\nLine four\nLine five",
  );
  expect((await composer(page).boundingBox())?.height ?? 0).toBeGreaterThan(
    initialHeight,
  );
  await expect.poll(lowerEdge).toBe(initialEdge);
  expect(await panel.evaluate((el) => el.scrollTop)).toBe(0);

  // Quiet below half limit (99 bytes), then shows remaining bytes at 100 bytes.
  await composer(page).fill("a".repeat(99));
  await expect(page.locator(".messages-byte-count")).toBeEmpty();
  await composer(page).fill("a".repeat(140));
  await expect(page.locator(".messages-byte-count")).toHaveText(
    "60 bytes left",
  );
  await composer(page).fill("a".repeat(175));
  await expect(page.locator(".messages-byte-count")).toHaveText(
    "25 bytes left",
  );
  await expect(page.locator(".messages-byte-count")).toHaveClass(/is-warn/);

  // Truncates compound ZWJ family emoji (25 bytes) as a whole grapheme cluster.
  const family = "👨‍👩‍👧‍👦";
  await composer(page).fill(`${"a".repeat(190)}${family}`);
  await expect(composer(page)).toHaveValue("a".repeat(190));

  // Full at 200 bytes shows the plain explanation.
  await composer(page).fill("é".repeat(100));
  await expect(page.locator(".messages-byte-count")).toHaveText(
    "Message is full. Emoji and accented letters use more bytes than plain letters.",
  );
  await expectAccessible(page);
});

test("sends on desktop Enter, adds line on Shift+Enter, ignores IME composition, and inserts newline on touch viewport", async ({
  page,
}) => {
  const service = new MessageService();
  await openConversation(page, service, DIRECT);

  // Desktop wide fine pointer: Shift+Enter adds a newline, Enter sends.
  await composer(page).click();
  await composer(page).pressSequentially("First line");
  await composer(page).press("Shift+Enter");
  await composer(page).pressSequentially("Second line");
  await expect(composer(page)).toHaveValue("First line\nSecond line");
  expect(service.sent()).toHaveLength(0);

  // IME composition Enter must not submit.
  await composer(page).evaluate((el) => {
    el.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Enter",
        isComposing: true,
        bubbles: true,
        cancelable: true,
      }),
    );
  });
  expect(service.sent()).toHaveLength(0);

  await composer(page).press("Enter");
  await expect.poll(() => service.sent().length).toBe(1);
  expect(service.sent()[0]?.text).toBe("First line\nSecond line");

  // Narrow viewport (< 48rem): Enter inserts a newline instead of sending.
  await page.setViewportSize({ width: 390, height: 844 });
  await composer(page).click();
  await composer(page).pressSequentially("Phone line");
  await composer(page).press("Enter");
  await composer(page).pressSequentially("Next line");
  await expect(composer(page)).toHaveValue("Phone line\nNext line");
  expect(service.sent()).toHaveLength(1);
  await button(page, "Send").click();
  await expect.poll(() => service.sent().length).toBe(2);
  expect(service.sent()[1]?.text).toBe("Phone line\nNext line");
});

test("inserts emoji, quick replies, and @mentions from the + popover and closes on Escape with focus return", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[CHANNEL] = [message(1), message(2, { sender: valley })];
  await openConversation(page, service, CHANNEL);

  const moreBtn = button(page, "Insert emoji, quick reply, or mention");
  await moreBtn.click();
  const popover = page.getByRole("dialog", { name: "Insert into message" });
  await expect(popover).toBeVisible();
  await expectAccessible(page);

  // Escape closes and restores focus to the + button.
  await page.keyboard.press("Escape");
  await expect(popover).toHaveCount(0);
  await expect(moreBtn).toBeFocused();

  // Insert an emoji from the Emoji tab.
  await moreBtn.click();
  await popover.getByRole("button", { name: "Sailboat" }).click();
  await expect(popover).toHaveCount(0);
  await expect(composer(page)).toHaveValue("⛵");
  await expect(composer(page)).toBeFocused();

  // Insert a quick reply from the Quick replies tab.
  await moreBtn.click();
  await popover.getByRole("tab", { name: "Quick replies" }).click();
  await popover.getByRole("button", { name: "Copy, all clear here." }).click();
  await expect(composer(page)).toHaveValue("⛵ Copy, all clear here.");

  // Typing @ opens Mention tab filtered by typed text.
  await composer(page).pressSequentially(" @Val");
  await expect(popover).toBeVisible();
  await expect(popover.getByRole("tab", { name: "Mention" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await popover.getByRole("button", { name: /Fictional Valley/ }).click();
  await expect(composer(page)).toHaveValue(
    "⛵ Copy, all clear here. @Fictional Valley ",
  );
  await expect(popover).toHaveCount(0);
});

test("switches sending radio from the quiet button, shows MQTT cue, and explains lost-answer safe retry", async ({
  page,
}) => {
  const service = new MessageService();
  service.senders.senders = [
    {
      source_id: "harbor-light",
      name: "Harbor Light",
      physical_id: "!bbbb0001",
      ready: true,
      reason: null,
      channel_index: 0,
      over_mqtt: true,
    },
    {
      source_id: "bay-beacon",
      name: "Bay Beacon",
      physical_id: "!bbbb0002",
      ready: true,
      reason: null,
      channel_index: 0,
      over_mqtt: false,
    },
    {
      source_id: "pine-relay",
      name: "Pine Relay",
      physical_id: "!bbbb0003",
      ready: false,
      reason: "radio_channel_missing",
      channel_index: null,
      over_mqtt: false,
    },
  ];
  await openConversation(page, service, CHANNEL);

  const radioBtn = page.getByRole("button", {
    name: /From Harbor Light \(via MQTT\)/,
  });
  await expect(radioBtn).toBeVisible();
  await expect(page.locator(".messages-readers")).toContainText("over MQTT");

  await radioBtn.click();
  const dialog = page.getByRole("dialog", { name: "Choose sending radio" });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("This radio does not have the channel.");
  await expectAccessible(page);

  await dialog.getByRole("radio", { name: /Bay Beacon/ }).click();
  await expect(dialog).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /From Bay Beacon$/ }),
  ).toBeFocused();
  await expect(page.locator(".messages-readers")).not.toContainText(
    "over MQTT",
  );

  // Lost HTTP response keeps attempt key and explains safe retry.
  await composer(page).fill("Dock check");
  service.nextSend = (route) => route.abort("connectionreset");
  await button(page, "Send").click();
  await expect(
    page.getByText(
      /BunnyUI did not get an answer\. Press Send to retry safely/,
    ),
  ).toBeVisible();
  await button(page, "Send").click();
  await expect.poll(() => service.sent().length).toBe(2);
  expect(service.sent()[1]?.key).toBe(service.sent()[0]?.key);
  await expect(page.getByText(/BunnyUI did not get an answer/)).toHaveCount(0);
});
