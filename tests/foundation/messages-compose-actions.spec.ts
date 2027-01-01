import { expect, type Page, test } from "@playwright/test";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  CHANNEL,
  DIRECT,
  MessageService,
  message,
  radio,
  valley,
} from "./messages-mock";
import { expectAccessible } from "./page-checks";
import { problem } from "./rules-mock";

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

test("shows React, Reply, Copy, and Details via keyboard without mouse, copies text, and keeps focus", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const writes: string[] = [];
    (window as unknown as { __copied: string[] }).__copied = writes;
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: async (text: string) => {
          writes.push(text);
        },
      },
      configurable: true,
    });
  });

  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { text: "Bridge clear at mile four." }),
    message(2, { sender: valley, text: "Copy that." }),
  ];
  await openConversation(page, service, CHANNEL);

  const first = page
    .locator(".message")
    .filter({ hasText: "Bridge clear at mile four." });
  const toolbar = first.getByRole("toolbar", {
    name: "Actions for message from Fictional Ridge",
  });
  // Exactly one tab stop inside each message toolbar (roving tabindex).
  await expect(toolbar.locator("button[tabindex='0']")).toHaveCount(1);
  await expect(toolbar.locator("button[tabindex='-1']")).toHaveCount(3);

  const reactBtn = toolbar.getByRole("button", { name: "React", exact: true });
  const replyBtn = toolbar.getByRole("button", { name: "Reply", exact: true });
  const copyBtn = toolbar.getByRole("button", { name: "Copy", exact: true });
  const detailsBtn = toolbar.getByRole("button", {
    name: "Details",
    exact: true,
  });

  await reactBtn.focus();
  await expect(reactBtn).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(replyBtn).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(copyBtn).toBeFocused();
  await page.keyboard.press("End");
  await expect(detailsBtn).toBeFocused();
  await page.keyboard.press("Home");
  await expect(reactBtn).toBeFocused();

  // Copy copies the text, flips label to Copied, and keeps focus on the button.
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  const copiedBtn = toolbar.getByRole("button", {
    name: "Copied",
    exact: true,
  });
  await expect(copiedBtn).toBeVisible();
  await expect(copiedBtn).toBeFocused();
  expect(
    await page.evaluate(
      () => (window as unknown as { __copied: string[] }).__copied,
    ),
  ).toEqual(["Bridge clear at mile four."]);

  // Open Details via keyboard, then close with Escape and restore focus.
  await page.keyboard.press("ArrowRight");
  await expect(detailsBtn).toBeFocused();
  await page.keyboard.press("Enter");
  const drawer = first.getByRole("region", { name: "Message details" });
  await expect(drawer).toBeVisible();
  await drawer.getByRole("button", { name: "Close details" }).focus();
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);
  await expect(detailsBtn).toBeFocused();

  // Touch / narrow viewport reveals one visible quiet … button on each message.
  await page.setViewportSize({ width: 390, height: 844 });
  const moreBtn = first.getByRole("button", {
    name: "Actions for message from Fictional Ridge",
  });
  await expect(moreBtn).toBeVisible();
  await expect(moreBtn).toHaveText("…");
  await moreBtn.click();
  await expect(reactBtn).toBeVisible();
});

test("groups reactions with counts, prevents duplicate own reaction, sends custom 16-byte reaction, and shows Who reacted", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { text: "Ridge weather clear." }),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      receptions: [],
      delivery: {
        command_id: "cmd-rx-1",
        source_id: "fictional-radio",
        state: "sent",
        reason: null,
        changed_at: "2026-12-24T12:30:00Z",
      },
    }),
    message(3, {
      sender: valley,
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
    }),
  ];
  await openConversation(page, service, CHANNEL);

  const first = page
    .locator(".message")
    .filter({ hasText: "Ridge weather clear." });
  const pill = first.getByRole("button", {
    name: "👍, 2 reactions, includes yours",
  });
  await expect(pill).toBeVisible();
  await expect(pill.locator(".message-rx-self-dot")).toHaveCount(1);

  // Opening React shows airtime line and marks already-sent 👍 without transmitting a duplicate.
  await first.hover();
  await first.getByRole("button", { name: "React", exact: true }).click();
  await expect(first).toContainText("Sent by radio from Fictional radio");
  const alreadyThumbs = first.getByRole("button", {
    name: "Already sent Thumbs up",
  });
  await expect(alreadyThumbs).toHaveAttribute("aria-pressed", "true");
  await alreadyThumbs.click();
  expect(service.sent()).toHaveLength(0);
  const who = first.getByRole("region", { name: "👍 Who reacted" });
  await expect(who).toBeVisible();
  await expect(who).toContainText("Fictional radio (you)");
  await expect(who).toContainText("Fictional Valley");
  await expectAccessible(page);

  // Custom reaction enforces 16-byte limit and sends valid custom emoji.
  await first.getByRole("button", { name: "React", exact: true }).click();
  await first.getByRole("button", { name: "Any emoji" }).click();
  const customInput = first.getByRole("textbox", {
    name: "Any emoji or short reaction",
  });
  await customInput.fill("12345678901234567");
  await expect(first.getByRole("alert")).toHaveText("Too long for a reaction");
  const customSend = first
    .locator(".message-custom-rx-row")
    .getByRole("button", { name: "React", exact: true });
  await expect(customSend).toBeDisabled();

  await customInput.fill("⛵");
  await expect(first.getByRole("alert")).toHaveCount(0);
  await expect(customSend).toBeEnabled();
  await customSend.click();
  await expect.poll(() => service.sent().length).toBe(1);
  expect(service.sent()[0]?.text).toBe("⛵");
  await expect(
    first.getByRole("button", { name: "⛵, 1 reaction, includes yours" }),
  ).toBeVisible();
});

test("scopes pending state to one reaction or cancel button and shows reaction error inline", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { text: "First trail note." }),
    message(2, { sender: valley, text: "Second trail note." }),
  ];
  await openConversation(page, service, CHANNEL);

  const first = page
    .locator(".message")
    .filter({ hasText: "First trail note." });
  const second = page
    .locator(".message")
    .filter({ hasText: "Second trail note." });

  await first.hover();
  await first.getByRole("button", { name: "React", exact: true }).click();

  let releaseFirst = (): void => {};
  const heldFirst = new Promise<void>((resolve) => {
    releaseFirst = resolve;
  });
  service.nextSend = async (route) => {
    await heldFirst;
    await problem(route, 503, "radio_busy", "Radio is busy right now.");
  };

  const thumbsUp = first.getByRole("button", {
    name: "Send reaction: Thumbs up",
  });
  const heart = first.getByRole("button", { name: "Send reaction: Heart" });
  await thumbsUp.click();

  // Only Thumbs up is disabled; Heart and the second message stay usable.
  await expect(thumbsUp).toBeDisabled();
  await expect(heart).toBeEnabled();
  await second.hover();
  await expect(
    second.getByRole("button", { name: "React", exact: true }),
  ).toBeEnabled();

  releaseFirst();
  await expect(first.locator(".message-reaction-error")).toContainText(
    "Radio is busy right now.",
  );
  await expect(second.locator(".message-reaction-error")).toHaveCount(0);
});

test("passes 320 px reflow, light and dark themes, reduced motion, and axe across composer, tray, and drawers", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const service = new MessageService();
  service.messages[CHANNEL] = [
    message(1, { text: "Trail check from ridge." }),
    message(2, {
      sender: valley,
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
    }),
  ];
  await openConversation(page, service, CHANNEL);

  for (const theme of ["light", "dark"] as const) {
    await page.evaluate((value) => {
      document.documentElement.dataset.theme = value;
    }, theme);
    for (const viewport of [
      { width: 320, height: 800 },
      { width: 1440, height: 900 },
    ]) {
      await page.setViewportSize(viewport);
      const first = page
        .locator(".message")
        .filter({ hasText: "Trail check from ridge." });
      if (viewport.width < 768) {
        const trigger = first.getByRole("button", {
          name: "Actions for message from Fictional Ridge",
        });
        if ((await trigger.getAttribute("aria-expanded")) !== "true")
          await trigger.click();
      } else {
        await first.hover();
      }
      const reactBtn = first.getByRole("button", {
        name: "React",
        exact: true,
      });
      if ((await reactBtn.getAttribute("aria-expanded")) !== "true")
        await reactBtn.click();
      await expectAccessible(page);
      await reactBtn.click();

      const pill = first.getByRole("button", { name: "👍, 1 reaction" });
      if ((await pill.getAttribute("aria-expanded")) !== "true")
        await pill.click();
      await expectAccessible(page);
      await pill.click();
    }
  }
});
