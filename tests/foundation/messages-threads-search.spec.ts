import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { fixtureMetadata, renewedSignIn, signInFixture } from "./fixture-auth";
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
import { MessageSearchMock } from "./messages-search-mock";
import { expectAccessible, settled, withPermissions } from "./page-checks";
import { problem } from "./rules-mock";
import {
  controlEvents,
  emitEvent,
  openPlace,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";

const UNSTORED_CHANNEL = "00000000-0000-7000-8000-0000000000c2";
const SHOT_DIR = "/tmp/opencode/w3-shots";
const signIn = renewedSignIn();

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
});

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== fixtureMetadata.origin && url.protocol !== "blob:") {
      await route.abort();
    } else {
      await route.continue();
    }
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

function firstConversation(service: MessageService) {
  const first = service.list.conversations[0];
  if (!first) throw new Error("Expected at least one conversation.");
  return first;
}

async function setupService(page: Page): Promise<{
  service: MessageService;
  search: MessageSearchMock;
}> {
  const service = new MessageService();
  const search = new MessageSearchMock(service);
  await service.install(page);
  await search.install(page);
  return { service, search };
}

async function openChannel(page: Page): Promise<void> {
  await page.goto("/messages");
  await settled(page);
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Fictional trail" }),
  ).toBeVisible();
  await settled(page);
}

test("jumps from an unloaded reply quote via around, keeps position across live updates, distinguishes unreceived parents, and returns to reply", async ({
  page,
}) => {
  await controlEvents(page);
  const { service } = await setupService(page);
  // 150 messages so around=message-10 (window limit 100 on refresh) never reaches newest message-151.
  const list = Array.from({ length: 150 }, (_, index) => {
    const seq = index + 1;
    if (seq === 10) {
      return message(seq, {
        sender: ridge,
        text: "Footbridge planks at Maple Creek looked loose after the rain.",
      });
    }
    if (seq === 149) {
      return message(seq, {
        sender: valley,
        answers_packet: true,
        reply_to: null,
        reply_preview: null,
        text: "Answering a packet this server missed.",
      });
    }
    if (seq === 150) {
      return message(seq, {
        sender: valley,
        answers_packet: true,
        reply_to: "message-10",
        text: "Checked the Maple Creek planks this morning and marked them.",
      });
    }
    return message(seq);
  });
  service.messages[CHANNEL] = list;
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 150,
  };

  await openChannel(page);

  // Unreceived parent is clearly distinct and not a button.
  const unreceivedMsg = page.locator("#msg-message-149");
  await expect(unreceivedMsg.locator(".reply-quote-unreceived")).toContainText(
    "Reply to an earlier message",
  );
  await expect(unreceivedMsg.locator(".reply-quote-unreceived")).toContainText(
    "The original packet was not received by this server.",
  );
  await expect(unreceivedMsg.locator(".reply-quote-btn")).toHaveCount(0);

  // Unloaded parent renders interactive Load and jump button.
  const replyMsg = page.locator("#msg-message-150");
  const quoteBtn = replyMsg.locator(".reply-quote-btn");
  await expect(quoteBtn).toContainText("Load and jump");
  await expect(quoteBtn).toContainText(
    "Footbridge planks at Maple Creek looked loose",
  );
  await expect(page.locator("#msg-message-10")).toHaveCount(0);

  await quoteBtn.click();

  const parentMsg = page.locator("#msg-message-10");
  await expect(parentMsg).toBeVisible();
  await expect(parentMsg).toBeFocused();
  await expect(
    page.getByText("Showing the answered message in its original place."),
  ).toBeVisible();
  const newerBtn = page.getByRole("button", { name: "Newer messages" });
  await expect(newerBtn).toBeVisible();

  const scrollRegion = page.getByRole("region", { name: "Message history" });
  const scrollBefore = await scrollRegion.evaluate((el) => el.scrollTop);

  // Live change arrives while reading the jumped window.
  service.messages[CHANNEL] = [
    ...service.messages[CHANNEL],
    message(151, {
      sender: ridge,
      text: "Newest live report 151 at the end.",
    }),
  ];
  await emitEvent(page);

  // Wait for the background refresh to settle, then verify neither scroll nor window end joined.
  await expect(parentMsg).toBeVisible();
  await expect(newerBtn).toBeVisible();
  await expect(page.locator("#msg-message-151")).toHaveCount(0);
  const scrollAfter = await scrollRegion.evaluate((el) => el.scrollTop);
  expect(Math.abs(scrollAfter - scrollBefore)).toBeLessThan(8);

  // Return to reply jumps back to message-150 and clears the return strip.
  await page.getByRole("button", { name: "Return to reply" }).click();
  await expect(replyMsg).toBeVisible();
  await expect(replyMsg).toBeFocused();
  await expect(
    page.getByText("Showing the answered message in its original place."),
  ).toHaveCount(0);
});

test("filters a busy channel to one reply chain via Reply chains menu or Follow chip and returns to All", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  const base = Array.from({ length: 55 }, (_, i) => message(i + 1));
  // Chain 1: loaded root at 51 with 2 replies (52, 54).
  base[50] = message(51, {
    sender: ridge,
    text: "North ridge repeater held at 82% battery overnight.",
  });
  base[51] = message(52, {
    sender: valley,
    answers_packet: true,
    reply_to: "message-51",
    text: "Good to hear, checking south bluff now.",
  });
  base[52] = message(53, {
    sender: ridge,
    text: "Standalone trail status update.",
  });
  base[53] = message(54, {
    sender: ridge,
    answers_packet: true,
    reply_to: "message-52",
    text: "South bluff dropped to 64% before sunrise.",
  });
  // Chain 2: unloaded root at message-2 with 1 loaded reply at 55.
  base[1] = message(2, {
    sender: valley,
    text: "Footbridge planks at Maple Creek looked loose.",
  });
  base[54] = message(55, {
    sender: ridge,
    answers_packet: true,
    reply_to: "message-2",
    text: "Marked the approach with orange tape.",
  });
  service.messages[CHANNEL] = base;
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 55,
  };

  await openChannel(page);

  const chainsToggle = page.getByRole("button", { name: "Reply chains (2)" });
  await expect(chainsToggle).toBeVisible();
  await chainsToggle.click();

  const menu = page.locator(".chain-menu");
  await expect(menu).toContainText("Fictional Ridge: North ridge repeater…");
  await expect(menu).toContainText("Fictional Valley: Footbridge planks at…");
  await expect(menu).toContainText("Linked by single Meshtastic reply IDs.");
  await expect(menu).toContainText("Showing chains in loaded messages.");

  // Escape closes menu and restores focus to Reply chains toggle.
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(chainsToggle).toBeFocused();

  // Follow chip on chain root filters the visible messages.
  const followChip = page
    .locator("#msg-message-51")
    .getByRole("button", { name: "Follow 2 replies" });
  await expect(followChip).toBeVisible();
  await followChip.click();

  await expect(page.locator(".chain-banner")).toContainText(
    "Linked by single Meshtastic reply IDs. Full channel order is unchanged.",
  );
  await expect(page.locator("#msg-message-51")).toBeVisible();
  await expect(page.locator("#msg-message-52")).toBeVisible();
  await expect(page.locator("#msg-message-54")).toBeVisible();
  await expect(page.locator("#msg-message-53")).toHaveCount(0);
  await expect(page.locator("#msg-message-55")).toHaveCount(0);

  const showAll = page.getByRole("button", { name: "Show all", exact: true });
  await expect(showAll).toBeFocused();
  await showAll.click();

  await expect(page.locator("#msg-message-53")).toBeVisible();
  await expect(page.locator("#msg-message-55")).toBeVisible();
  await expect(chainsToggle).toBeFocused();
});

test("searches via POST body privately, filters, pages, highlights safely, and steps Prev and Next across two conversations including own messages", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service, search } = await setupService(page);

  // Add an unsearchable channel without saved text.
  service.list.conversations.push({
    ...firstConversation(service),
    id: UNSTORED_CHANNEL,
    channel: "Beacon Test",
    stores_text: false,
    unread: 0,
    read_sequence: 0,
  });
  service.messages[UNSTORED_CHANNEL] = [
    message(1, { text: null, text_state: "not_stored" }),
  ];

  // Channel has 65 messages: an own outgoing match at message-5 (unloaded!) + 26 more matches for pagination + a missing-text message.
  const channelMessages: ReturnType<typeof message>[] = [];
  for (let i = 1; i <= 65; i += 1) {
    if (i === 5) {
      channelMessages.push(
        message(i, {
          sender: radio,
          outgoing: true,
          origin: "web",
          delivery: delivery({ state: "sent", can_cancel: false }),
          text: "Checked bridge 50% <script>alert(1)</script> bolt repair on channel.",
        }),
      );
    } else if (i === 6) {
      channelMessages.push(message(i, { text: null, text_state: "expired" }));
    } else if (i >= 10 && i <= 35) {
      channelMessages.push(
        message(i, {
          sender: valley,
          text: `Trail bridge 50% <script> check number ${i}.`,
        }),
      );
    } else {
      channelMessages.push(message(i));
    }
  }
  service.messages[CHANNEL] = channelMessages;
  service.messages[DIRECT] = [
    message(200, {
      sender: ridge,
      text: "Direct bridge 50% <script> note from Cedar.",
    }),
  ];

  await page.goto("/messages");
  await settled(page);

  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", {
    name: "Search stored message text",
  });
  await expect(queryBox).toBeFocused();

  const secretWord = "bridge 50% <script>";
  await queryBox.fill(secretWord);
  await queryBox.press("Enter");

  // 28 total matches (1 in Direct + 27 in Channel): first page shows 25 + Load more matches.
  await expect(
    page.getByText("Showing 25 matches (more available)"),
  ).toBeVisible();
  await expect(
    page.getByText(
      "Not searched: Beacon Test does not save message text, and 2 messages have no saved text.",
    ),
  ).toBeVisible();

  // Verify POST body and strict privacy invariants.
  const lastReq = search.requests.at(-1);
  expect(lastReq).toBeDefined();
  expect(lastReq?.method).toBe("POST");
  expect(new URL(lastReq?.url ?? "http://localhost").search).toBe("");
  expect(lastReq?.body.query).toBe(secretWord);

  const privacy = await page.evaluate(() => ({
    url: window.location.href,
    historyState: JSON.stringify(window.history.state),
    localStorage: JSON.stringify(window.localStorage),
    sessionStorage: JSON.stringify(window.sessionStorage),
    title: document.title,
    scriptTagsInResults: document.querySelectorAll(".search-results script")
      .length,
  }));
  for (const field of [
    privacy.url,
    privacy.historyState,
    privacy.localStorage,
    privacy.sessionStorage,
    privacy.title,
  ]) {
    expect(field).not.toContain("bridge");
    expect(field).not.toContain("50%");
    expect(field).not.toContain("message-5");
  }
  expect(privacy.scriptTagsInResults).toBe(0);
  await expect(
    page.locator(".search-results mark.messages-hit").first(),
  ).toBeVisible();

  // Cursor pagination loads remaining matches.
  await page.getByRole("button", { name: "Load more matches" }).click();
  await expect(
    page.getByText("28 matches across saved conversations"),
  ).toBeVisible();

  // Narrow by Person filter and check request body.
  const personInput = page.getByRole("combobox", { name: "Person" });
  await personInput.fill("Fictional radio");
  await expect(
    page.getByText("1 match across saved conversations"),
  ).toBeVisible();
  expect(search.requests.at(-1)?.body.sender_id).toBe(radio.id);

  // Reset person filter and test Date filter.
  await personInput.fill("");
  await page.getByLabel("Date", { exact: true }).selectOption("7d");
  expect(search.requests.at(-1)?.body.since).toBeTruthy();
  await page.getByLabel("Date", { exact: true }).selectOption("30d");

  // Narrow by Conversation filter.
  const convInput = page.getByRole("combobox", { name: "Conversation" });
  await convInput.fill("Fictional Ridge");
  await expect(
    page.getByText("1 match across saved conversations"),
  ).toBeVisible();
  expect(search.requests.at(-1)?.body.conversation_id).toBe(DIRECT);
  await convInput.fill("");

  // Load all 28 matches again, then select match 1 (in Direct) and step Next into Channel, and test own message Selected match!
  await expect(
    page.getByText("Showing 25 matches (more available)"),
  ).toBeVisible();
  await page.getByRole("button", { name: "Load more matches" }).click();
  await expect(
    page.getByText("28 matches across saved conversations"),
  ).toBeVisible();

  // Hit 0 is in Direct (seq 200); Hit 1 is in Channel (seq 35); Hit 27 is own outgoing message-5 in Channel.
  await page.locator(".search-hit").first().click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Fictional Ridge" }),
  ).toBeVisible();
  await expect(page.getByText("Match 1 of 28", { exact: true })).toBeVisible();
  await expect(
    page.locator("#msg-message-200").getByText("Selected match"),
  ).toBeVisible();

  // Step Next across to the second conversation (Fictional trail).
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Fictional trail" }),
  ).toBeVisible();
  await expect(page.getByText("Match 2 of 28", { exact: true })).toBeVisible();
  await expect(
    page.locator("#msg-message-35").getByText("Selected match"),
  ).toBeVisible();

  // Step Prev back to Direct.
  await page.getByRole("button", { name: "Prev", exact: true }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Fictional Ridge" }),
  ).toBeVisible();
  await expect(page.getByText("Match 1 of 28", { exact: true })).toBeVisible();

  // Back to results preserves query and results; select the own outgoing message (last hit).
  await page.getByRole("button", { name: "Back to results" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Search messages" }),
  ).toBeVisible();
  await expect(queryBox).toHaveValue(secretWord);

  await page.locator(".search-hit").last().click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Fictional trail" }),
  ).toBeVisible();
  const ownHit = page.locator("#msg-message-5");
  await expect(ownHit).toBeVisible();
  await expect(ownHit.getByText("Selected match")).toBeVisible();
  await expect(
    page.getByText("Showing messages before and after this match."),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Jump to newest" }),
  ).toBeVisible();

  // In this thread opens SearchPane scoped to Fictional trail.
  await page.getByRole("button", { name: "In this thread" }).click();
  await expect(
    page.getByRole("button", { name: "In Fictional trail" }),
  ).toHaveAttribute("aria-pressed", "true");
});

test("clears search results when messages:read is withdrawn and removes deleted results", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.messages[CHANNEL] = [
    message(1, { text: "Ephemeral bridge report alpha" }),
    message(2, { text: "Ephemeral bridge report beta" }),
  ];
  service.messages[DIRECT] = [];

  await page.goto("/messages");
  await settled(page);

  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", {
    name: "Search stored message text",
  });
  await queryBox.fill("Ephemeral");
  await queryBox.press("Enter");
  await expect(page.locator(".search-hit")).toHaveCount(2);

  // Open first hit, then delete its text on the server and refresh.
  await page.locator(".search-hit").first().click();
  await expect(page.locator("#msg-message-2")).toBeVisible();
  service.erase(CHANNEL, "message-2");
  await refreshObservations(page);
  await expect(page.locator("#msg-message-2")).toContainText("Text deleted");

  await page.getByRole("button", { name: "Back to results" }).click();
  await expect(page.locator(".search-hit")).toHaveCount(1);
  await expect(page.locator(".search-results")).not.toContainText(
    "Ephemeral bridge report beta",
  );

  // Withdraw messages:read permission and recheck.
  await withPermissions(page, ["observe:read"]);
  await refreshObservations(page);
  await expect(
    page.getByText("This page needs an account that can read messages."),
  ).toBeVisible();

  // Restore messages:read: previous search query and results must be gone from session state.
  await withPermissions(page, ["observe:read", "messages:read"]);
  await page.getByRole("button", { name: "Check access again" }).click();
  await expect(
    page.getByRole("button", { name: "Search", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(
    page.getByRole("searchbox", { name: "Search stored message text" }),
  ).toHaveValue("");
  await expect(page.locator(".search-hit")).toHaveCount(0);
  await expect(
    page.getByText("Enter words or choose a filter to search saved messages."),
  ).toBeVisible();
});

test("handles 503 search_timed_out and empty search states with recovery", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service, search } = await setupService(page);
  service.messages[CHANNEL] = [message(1, { text: "Repeater battery good" })];
  service.messages[DIRECT] = [];

  await page.goto("/messages");
  await settled(page);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", {
    name: "Search stored message text",
  });

  search.nextSearch = (route) =>
    problem(route, 503, "search_timed_out", "Search timed out.");
  await queryBox.fill("battery");
  await queryBox.press("Enter");
  await expect(
    page.getByText(
      "Search took too long. Add more words, or narrow the person, conversation, or date.",
    ),
  ).toBeVisible();

  await page.getByRole("button", { name: "Try again" }).click();
  await expect(
    page.getByText("1 match across saved conversations"),
  ).toBeVisible();

  await queryBox.fill("nonexistentterm");
  await queryBox.press("Enter");
  await expect(
    page.getByText("No saved messages match your search."),
  ).toBeVisible();
});

test("passes 1440, 768, and 320 px layout, light and dark themes, reduced motion, and axe", async ({
  page,
}) => {
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.list.conversations.push({
    ...firstConversation(service),
    id: UNSTORED_CHANNEL,
    channel: "Beacon Test",
    stores_text: false,
    unread: 0,
    read_sequence: 0,
  });
  service.messages[CHANNEL] = [
    message(1, {
      sender: ridge,
      text: "Footbridge planks at Maple Creek looked loose after the rain.",
    }),
    message(2, {
      sender: valley,
      answers_packet: true,
      reply_to: "message-1",
      text: "I walked out to the Maple Creek bridge at first light.",
    }),
    message(3, {
      sender: radio,
      outgoing: true,
      origin: "web",
      answers_packet: true,
      reply_to: "message-2",
      delivery: delivery({ state: "sent", can_cancel: false }),
      text: "Thanks, bringing spare bridge bolts at 11.",
    }),
    message(4, {
      sender: valley,
      answers_packet: true,
      reply_to: null,
      reply_preview: null,
      text: "Answering a packet before this server started.",
    }),
  ];
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 4,
  };

  for (const theme of ["light", "dark"] as const) {
    await page.addInitScript((selectedTheme) => {
      localStorage.setItem("bunnyui.theme", selectedTheme);
    }, theme);

    for (const viewport of [
      { width: 1440, height: 900, tag: "1440" },
      { width: 768, height: 900, tag: "768" },
      { width: 320, height: 640, tag: "320" },
    ]) {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      await openChannel(page);
      await page.evaluate((selectedTheme) => {
        document.documentElement.dataset.theme = selectedTheme;
      }, theme);
      await expectAccessible(page);
      await page.screenshot({
        path: resolve(SHOT_DIR, `threads-${viewport.tag}-${theme}.png`),
      });

      await openPlace(page, "Messages");
      await page.getByRole("button", { name: "Search", exact: true }).click();
      const box = page.getByRole("searchbox", {
        name: "Search stored message text",
      });
      await box.fill("bridge");
      await box.press("Enter");
      await expect(page.locator(".search-hit")).toHaveCount(3);
      await expectAccessible(page);
      await page.screenshot({
        path: resolve(SHOT_DIR, `search-${viewport.tag}-${theme}.png`),
      });
    }
  }
});
