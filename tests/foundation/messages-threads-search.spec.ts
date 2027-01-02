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
import {
  captureReference,
  expectAccessible,
  settled,
  withPermissions,
} from "./page-checks";
import { problem } from "./rules-mock";
import {
  controlEvents,
  emitEvent,
  openPlace,
  refreshObservations,
  stopLiveUpdates,
} from "./workspace-controls";

const UNSTORED_CHANNEL = "00000000-0000-7000-8000-0000000000c2";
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

  // The quote of a parent that is not loaded yet leads to it as well.
  const replyMsg = page.locator("#msg-message-150");
  const quoteBtn = replyMsg.locator(".reply-quote-btn");
  await expect(quoteBtn).toBeEnabled();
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
  await emitEvent(page, "messages.changed");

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

test("shows the name of a mentioned radio everywhere, and keeps the ID in what it copies, sends, and finds", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const copied: string[] = [];
    Object.assign(window, { copied });
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async (text: string) => void copied.push(text) },
      configurable: true,
    });
  });
  const { service } = await setupService(page);
  const text = "@!AAAA0002 can you ask @!cccc0009 to call @!aaaa0001?";
  const shown =
    "@Fictional Valley can you ask @!cccc0009 to call @Fictional Ridge?";
  service.messages[CHANNEL] = [
    message(1, { text }),
    message(2, {
      sender: valley,
      answers_packet: true,
      reply_to: "message-1",
      text: "I can.",
    }),
  ];
  service.update(CHANNEL, {
    nodes: [valley],
    unread: 0,
    read_sequence: 2,
    latest: {
      sender: ridge,
      outgoing: false,
      origin: "radio",
      text,
      text_state: "stored",
    },
  });
  await openChannel(page);

  const first = page.locator("#msg-message-1");
  await expect(first.locator(".message-text")).toHaveText(shown);
  await expect(first.locator(".messages-mention")).toHaveText([
    "@Fictional Valley",
    "@Fictional Ridge",
  ]);
  await expect(
    page.getByRole("link", { name: /Fictional trail/ }),
  ).toContainText(`Fictional Ridge: ${shown}`);
  await expect(page.locator("#msg-message-2 .reply-quote-btn")).toContainText(
    shown,
  );

  await first.hover();
  await first.getByRole("button", { name: "Copy", exact: true }).click();
  expect(
    await page.evaluate(
      () => (window as unknown as { copied: string[] }).copied,
    ),
  ).toEqual([text]);
  await first.getByRole("button", { name: "Reply", exact: true }).click();
  await expect(page.locator(".messages-reply")).toContainText(shown);
  await page.getByRole("button", { name: "Remove reply" }).click();

  // The opening words are those of the name and not of the ID.
  await first.getByRole("button", { name: "1 reply" }).click();
  await expect(page.locator(".chain-banner-title")).toContainText(
    "Fictional Ridge: @Fictional Valley can… (2 messages)",
  );
  await page.getByRole("button", { name: "Show all" }).click();

  // The server looks at the stored text, so a match in the ID marks the whole name.
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("searchbox").fill("aaaa0001");
  await page.keyboard.press("Enter");
  await expect(page.locator(".search-results mark.messages-hit")).toHaveText(
    "@Fictional Ridge",
  );
});

test("shows one exchange from the answered message, and returns with Show all or Escape", async ({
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

  // Only an answered message that is loaded offers its exchange.
  await expect(page.locator(".chain-link-btn")).toHaveCount(1);
  const replies = page
    .locator("#msg-message-51")
    .getByRole("button", { name: "2 replies" });
  await replies.click();

  const banner = page.locator(".chain-banner");
  await expect(banner).toContainText(
    "Fictional Ridge: North ridge repeater… (3 messages)",
  );
  await expect(banner).toContainText("Only loaded messages are shown.");
  for (const shown of [51, 52, 54])
    await expect(page.locator(`#msg-message-${shown}`)).toBeVisible();
  for (const hidden of [53, 55])
    await expect(page.locator(`#msg-message-${hidden}`)).toHaveCount(0);

  const showAll = page.getByRole("button", { name: "Show all", exact: true });
  await expect(showAll).toBeFocused();
  await showAll.click();
  await expect(page.locator("#msg-message-53")).toBeVisible();
  await expect(page.locator("#msg-message-55")).toBeVisible();
  await expect(replies).toBeFocused();
  await expect(replies).toBeInViewport();

  // An open menu takes the first Escape, and the exchange the next one.
  await page.keyboard.press("Enter");
  await expect(showAll).toBeFocused();
  const more = page.getByRole("button", {
    name: "Insert emoji, quick reply, or mention",
  });
  await more.click();
  await page.keyboard.press("Escape");
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await expect(banner).toBeVisible();
  // The tip of a button under the pointer takes Escape as well.
  await page.mouse.move(0, 0);
  await showAll.focus();
  await page.keyboard.press("Escape");
  await expect(banner).toHaveCount(0);
  await expect(replies).toBeFocused();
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
    name: "Words",
    exact: true,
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

  // Reset person filter and test Date filter ("Any time" sends no dates; "Today" starts at local midnight).
  await personInput.fill("");
  await expect(page.getByLabel("Date", { exact: true })).toHaveValue("30d");
  await expect(
    page.getByLabel("Date", { exact: true }).locator("option[value='30d']"),
  ).toHaveText("Any time");
  expect(search.requests.at(-1)?.body.since).toBeNull();
  expect(search.requests.at(-1)?.body.until).toBeNull();

  await page.getByLabel("Date", { exact: true }).selectOption("1d");
  const since = () => search.requests.at(-1)?.body.since;
  const expectedMidnight = await page.evaluate(() => {
    const now = new Date();
    return new Date(
      now.getFullYear(),
      now.getMonth(),
      now.getDate(),
    ).toISOString();
  });
  await expect.poll(since).toBe(expectedMidnight);
  expect(search.requests.at(-1)?.body.until).toBeTruthy();

  await page.getByLabel("Date", { exact: true }).selectOption("7d");
  await expect.poll(since).not.toBe(expectedMidnight);
  expect(since()).toBeTruthy();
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

  // A wide screen keeps the query and results beside the conversation; select the own outgoing message (last hit).
  await expect(
    page.getByRole("heading", { level: 2, name: "Search messages" }),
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

  // Search this conversation opens SearchPane scoped to Fictional trail.
  await page.getByRole("button", { name: "Search this conversation" }).click();
  await expect(
    page.getByRole("button", { name: "In Fictional trail" }),
  ).toHaveAttribute("aria-pressed", "true");
});

test("keeps hidden messages unread while one exchange is shown, and returns to the answered message", async ({
  page,
}) => {
  await controlEvents(page);
  const { service } = await setupService(page);
  const items = Array.from({ length: 50 }, (_, index) => {
    const seq = index + 1;
    if (seq === 20) {
      return message(seq, {
        sender: ridge,
        text: "Mid-history chain root at report twenty.",
      });
    }
    if (seq === 22) {
      return message(seq, {
        sender: valley,
        answers_packet: true,
        reply_to: "message-20",
        text: "Mid-history chain last reply at report twenty-two.",
      });
    }
    return message(seq);
  });
  service.messages[CHANNEL] = items;
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 50,
  };

  await openChannel(page);
  service.writes.length = 0;

  // Focus the mid-history chain (only 2 messages visible, so filtered bottom is on screen).
  const reply = page.getByRole("button", { name: "1 reply", exact: true });
  await reply.click();
  await expect(page.locator("#msg-message-20")).toBeVisible();
  await expect(page.locator("#msg-message-22")).toBeVisible();
  await expect(page.locator("#msg-message-50")).toHaveCount(0);

  // A new unread message arrives while hidden by chain focus.
  service.receive(CHANNEL);
  const pageRefresh = page.waitForResponse(
    "**/api/v1/conversations/*/messages*",
  );
  await emitEvent(page, "messages.changed");
  await pageRefresh;

  // Nothing may be marked as read while the chain is focused.
  expect(service.writes.filter((entry) => entry.call === "read")).toHaveLength(
    0,
  );

  // Show all restores the full list at the answered message, not at the top or the end.
  await page.getByRole("button", { name: "Show all", exact: true }).click();
  await expect(reply).toBeFocused();
  await expect(page.locator("#msg-message-51")).toBeAttached();

  const positions = await page.evaluate(() => {
    const scroll = document.querySelector<HTMLElement>(".messages-scroll");
    const last = document.getElementById("msg-message-20");
    if (!scroll || !last) return null;
    const sRect = scroll.getBoundingClientRect();
    const lRect = last.getBoundingClientRect();
    return {
      scrollTop: scroll.scrollTop,
      lastVisible: lRect.bottom > sRect.top && lRect.top < sRect.bottom,
    };
  });
  expect(positions).not.toBeNull();
  expect(positions?.scrollTop).toBeGreaterThan(100);
  expect(positions?.lastVisible).toBe(true);
  // Newest message-51 is still below the viewport, so it remains unread.
  expect(service.writes.filter((entry) => entry.call === "read")).toHaveLength(
    0,
  );
});

test("clears search results when messages:read is withdrawn and removes deleted results", async ({
  page,
}) => {
  // One pane at a time, so the results have a way back.
  await page.setViewportSize({ width: 390, height: 800 });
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
    name: "Words",
    exact: true,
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

  // Text that was deleted while another page was open is not shown on return.
  await openPlace(page, "Map");
  service.erase(CHANNEL, "message-1");
  await openPlace(page, "Messages");
  await expect(
    page.getByText("No saved messages match your search."),
  ).toBeVisible();
  await expect(page.locator(".search-hit")).toHaveCount(0);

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
    page.getByRole("searchbox", { name: "Words", exact: true }),
  ).toHaveValue("");
  await expect(page.locator(".search-hit")).toHaveCount(0);
  await expect(
    page.getByText("Enter words or choose a filter to search saved messages."),
  ).toBeVisible();
});

test("keeps submitted query for paging, highlights, and refresh, preserves loaded pages without aborting visible loads, gates refresh on messages_cursor, and validates filters", async ({
  page,
}) => {
  await controlEvents(page);
  const { service, search } = await setupService(page);

  let snapshotSeq = 1;
  let messagesCursor = "epoch:10";
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const json = (await response.json()) as Record<string, unknown>;
    snapshotSeq += 1;
    await route.fulfill({
      response,
      json: {
        ...json,
        cursor: `epoch:${snapshotSeq}`,
        messages_cursor: messagesCursor,
      },
    });
  });

  // 75 matching messages (3 pages of 25) plus 5 non-matching alpha messages.
  const list: ReturnType<typeof message>[] = [];
  for (let i = 1; i <= 75; i += 1) {
    list.push(
      message(i, {
        sender: i % 2 === 0 ? valley : ridge,
        text: `Bridge check item ${i} on trail.`,
      }),
    );
  }
  for (let i = 76; i <= 80; i += 1) {
    list.push(
      message(i, {
        sender: ridge,
        text: `Alpha check item ${i}.`,
      }),
    );
  }
  service.messages[CHANNEL] = list;
  service.messages[DIRECT] = [];

  await page.goto("/messages");
  await settled(page);

  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", { name: "Words", exact: true });

  // Item 5: unmatched Person or Conversation shows field error and sends no search.
  const personInput = page.getByRole("combobox", { name: "Person" });
  await personInput.fill("Unknown Radio");
  await page.getByRole("button", { name: "Find matches" }).click();
  await expect(
    page.locator(".field-error", {
      hasText: "Choose a person from the list, or leave it empty.",
    }),
  ).toBeVisible();
  await expect(personInput).toHaveAttribute("aria-invalid", "true");
  expect(search.requests).toHaveLength(0);

  await personInput.fill("");
  const convInput = page.getByRole("combobox", { name: "Conversation" });
  await convInput.fill("Unknown Channel");
  await page.getByRole("button", { name: "Find matches" }).click();
  await expect(
    page.locator(".field-error", {
      hasText: "Choose a conversation from the list, or leave it empty.",
    }),
  ).toBeVisible();
  await expect(convInput).toHaveAttribute("aria-invalid", "true");
  expect(search.requests).toHaveLength(0);
  await convInput.fill("");

  // Item 1: submit "Bridge", then edit input to "Alpha" without submitting.
  await queryBox.fill("Bridge");
  await page.getByRole("button", { name: "Find matches" }).click();
  await expect(
    page.getByText("Showing 25 matches (more available)"),
  ).toBeVisible();

  await queryBox.fill("Alpha");
  // Highlighted terms in results must stay on the submitted word "Bridge".
  await expect(
    page.locator(".search-results mark.messages-hit").first(),
  ).toHaveText("Bridge");

  // Paging must send the submitted word "Bridge", not the unsubmitted edit "Alpha".
  await page.getByRole("button", { name: "Load more matches" }).click();
  await expect(
    page.getByText("Showing 50 matches (more available)"),
  ).toBeVisible();
  expect(search.requests.at(-1)?.body.query).toBe("Bridge");

  // Item 3: map-only live update (same messages_cursor) must trigger zero search requests.
  const requestsBeforeMap = search.requests.length;
  const mapSnapshot = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await mapSnapshot;
  expect(search.requests.length).toBe(requestsBeforeMap);

  // Item 2: start Load more matches (page 3 -> 75 hits) and fire a messages_cursor change while it is in flight.
  let releasePage3!: () => void;
  const page3Gate = new Promise<void>((resolveGate) => {
    releasePage3 = resolveGate;
  });
  let page3Started!: () => void;
  const page3StartedPromise = new Promise<void>((resolveStart) => {
    page3Started = resolveStart;
  });
  let page3Aborted = false;
  search.nextSearch = async (route) => {
    page3Started();
    await page3Gate;
    const body = route.request().postDataJSON() as { before?: string | null };
    const slice = list
      .filter((item) => item.text?.includes("Bridge"))
      .reverse();
    const startIdx = body.before
      ? slice.findIndex((item) => item.id === body.before) + 1
      : 0;
    const pageHits = slice.slice(startIdx, startIdx + 25).map((item) => ({
      conversation_id: CHANNEL,
      conversation_kind: "channel" as const,
      conversation_channel: "Fictional trail",
      conversation_everyone: false,
      conversation_nodes: [],
      message: item,
    }));
    try {
      await route.fulfill({
        json: {
          hits: pageHits,
          next_before: null,
          retention_days: 30,
          unsearchable_channels: [],
          unsearchable_channels_truncated: false,
          missing_text_count: 0,
        },
      });
    } catch {
      page3Aborted = true;
    }
  };

  await page.getByRole("button", { name: "Load more matches" }).click();
  await page3StartedPromise;

  // Trigger messages_cursor advance while page 3 is still in flight; it must not abort page 3.
  messagesCursor = "epoch:11";
  const duringLoadSnapshot = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await duringLoadSnapshot;

  releasePage3();
  expect(page3Aborted).toBe(false);
  await expect(
    page.getByText("75 matches across saved conversations"),
  ).toBeVisible();
  // Deferred background refresh ran with submitted "Bridge" (not "Alpha") and preserved all 75 hits!
  await expect
    .poll(() => search.requests.at(-1)?.body.limit)
    .toBeGreaterThanOrEqual(25);
  for (const req of search.requests) {
    expect(req.body.query).toBe("Bridge");
  }
  await expect(page.locator(".search-hit")).toHaveCount(75);

  // Select hit #60 (from page 3, message-16 since newest-first 75..1 -> index 59 is message-16).
  await page.locator(".search-hit").nth(59).click();
  await expect(page.getByText("Match 60 of 75", { exact: true })).toBeVisible();
  // Conversation highlights submitted word "Bridge", not unsubmitted "Alpha".
  await expect(
    page.locator("#msg-message-16 mark.messages-hit").first(),
  ).toHaveText("Bridge");

  // Another person deletes message-70 (not the selected match); refresh keeps all 74 hits and keeps message-16 selected!
  service.erase(CHANNEL, "message-70");
  messagesCursor = "epoch:12";
  const afterOtherDelete = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await afterOtherDelete;
  await expect(page.getByText("Match 59 of 74", { exact: true })).toBeVisible();

  // Another person deletes the selected match itself (message-16); match bar closes!
  service.erase(CHANNEL, "message-16");
  messagesCursor = "epoch:13";
  const afterSelectedDelete = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await afterSelectedDelete;
  await expect(page.locator(".search-match-bar")).toHaveCount(0);

  // Close search pane (neither results nor match bar in use): messages_cursor advance triggers 0 searches.
  await openPlace(page, "Messages");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  const requestsWhileHidden = search.requests.length;
  messagesCursor = "epoch:14";
  const hiddenSnapshot = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await hiddenSnapshot;
  expect(search.requests.length).toBe(requestsWhileHidden);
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
    name: "Words",
    exact: true,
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

test("clears open thread text immediately on Delete all messages and clears copies in drafts, replies, list, and search", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.messages[CHANNEL] = [
    message(1, {
      sender: ridge,
      text: "Secret trailhead code alpha",
    }),
    message(2, {
      sender: valley,
      answers_packet: true,
      reply_to: "message-1",
      text: "Copy that trailhead update",
    }),
  ];
  service.messages[DIRECT] = [
    message(9, {
      sender: ridge,
      text: "Secret direct ridge note",
    }),
  ];
  const secondConversation = service.list.conversations[1];
  if (!secondConversation) throw new Error("Expected direct conversation.");
  service.list.conversations = [
    {
      ...firstConversation(service),
      unread: 0,
      read_sequence: 2,
      latest_sequence: 2,
      latest: {
        sender: valley,
        outgoing: false,
        origin: "radio",
        text: "Copy that trailhead update",
        text_state: "stored",
      },
    },
    {
      ...secondConversation,
      unread: 0,
      read_sequence: 9,
      latest_sequence: 9,
      latest: {
        sender: ridge,
        outgoing: false,
        origin: "radio",
        text: "Secret direct ridge note",
        text_state: "stored",
      },
    },
  ];

  // Create a reply draft in DIRECT, then leave DIRECT closed.
  await page.goto(`/messages/${DIRECT}`);
  await settled(page);
  const directMsg = page.locator("#msg-message-9");
  await directMsg.hover();
  await directMsg.getByRole("button", { name: "Reply", exact: true }).click();
  await expect(page.locator(".messages-reply-snippet")).toContainText(
    "Secret direct ridge note",
  );

  // Open CHANNEL and create a reply draft answering message-1.
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await settled(page);
  const firstMsg = page.locator("#msg-message-1");
  await firstMsg.hover();
  await firstMsg.getByRole("button", { name: "Reply", exact: true }).click();
  await expect(page.locator(".messages-reply-snippet")).toContainText(
    "Secret trailhead code alpha",
  );

  // Also run a search that keeps message-2 with reply_preview of message-1.
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", { name: "Words", exact: true });
  await queryBox.fill("trailhead");
  await queryBox.press("Enter");
  await expect(page.locator(".search-hit")).toHaveCount(2);
  await expect(page.locator(".search-hit-reply")).toContainText(
    "Secret trailhead code alpha",
  );

  // Delete message-1 from Details: reply draft keeps reply target without leaked snippet,
  // loaded reply quote clears text, and search hit reply preview clears text.
  await firstMsg.hover();
  await firstMsg.getByRole("button", { name: "Details", exact: true }).click();
  await firstMsg
    .getByRole("button", { name: "Delete message", exact: true })
    .click();
  await page.getByRole("button", { name: "Delete message text" }).click();
  await expect(page.locator(".messages-reply-who")).toContainText(
    "Replying to Fictional Ridge",
  );
  await expect(page.locator(".messages-reply-snippet")).toHaveCount(0);
  await expect(page.locator("#msg-message-2 .reply-quote-btn")).toContainText(
    "Text deleted",
  );
  await expect(page.locator(".search-hit-reply")).toContainText("Text deleted");

  // Close search, open Advanced -> Delete all messages while making the open thread reload fail.
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page
    .locator("details.advanced > summary", {
      hasText: "Advanced: stored messages and older packets",
    })
    .click();

  let failThreadReload = false;
  await page.route(`**/api/v1/conversations/${CHANNEL}/messages*`, (route) => {
    if (failThreadReload && route.request().method() === "GET") {
      return problem(route, 500, "internal_error", "Reload failed.");
    }
    return route.fallback();
  });

  await page.getByRole("button", { name: "Delete all messages" }).click();
  failThreadReload = true;
  await page
    .getByRole("dialog", { name: "Delete all messages?" })
    .getByRole("button", { name: "Delete all messages" })
    .click();

  // Open thread drops its text immediately even though live updates are stopped and reload failed.
  await expect(page.locator(".messages-thread")).not.toContainText(
    "Copy that trailhead update",
  );
  await expect(page.locator(".messages-thread > .field-error")).toContainText(
    "Reload failed.",
  );

  // Switch to DIRECT (which was closed during Delete all messages): its draft snippet is cleared too.
  failThreadReload = false;
  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  await settled(page);
  await expect(page.locator(".messages-reply-who")).toContainText(
    "Replying to Fictional Ridge",
  );
  await expect(page.locator(".messages-reply-snippet")).toHaveCount(0);
});

test("hides stale search matches while rechecking, preserves loading when an earlier search aborts, and lands on the latest rapid Next jump", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service, search } = await setupService(page);

  // 160 messages with 3 far-apart matches so stepping Next triggers separate around loads.
  const items = Array.from({ length: 160 }, (_, index) => {
    const seq = index + 1;
    if (seq === 10 || seq === 80 || seq === 155) {
      return message(seq, {
        sender: ridge,
        text: `Beacon match number ${seq} on ridge.`,
      });
    }
    return message(seq);
  });
  service.messages[CHANNEL] = items;
  service.messages[DIRECT] = [];
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 160,
  };

  await page.goto("/messages");
  await settled(page);

  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", { name: "Words", exact: true });

  // Defect 5: aborted search #1 must not clear loading state of replacement search #2.
  let releaseFirst!: () => void;
  const firstGate = new Promise<void>((r) => {
    releaseFirst = r;
  });
  let releaseSecond!: () => void;
  const secondGate = new Promise<void>((r) => {
    releaseSecond = r;
  });
  let firstStarted!: () => void;
  const firstStartedPromise = new Promise<void>((r) => {
    firstStarted = r;
  });
  let secondStarted!: () => void;
  const secondStartedPromise = new Promise<void>((r) => {
    secondStarted = r;
  });
  let interceptCount = 0;
  await page.route("**/api/v1/messages/search*", async (route) => {
    interceptCount += 1;
    if (interceptCount === 1) {
      firstStarted();
      await firstGate;
      return route.fallback();
    }
    if (interceptCount === 2) {
      secondStarted();
      await secondGate;
      return route.fallback();
    }
    return route.fallback();
  });

  await queryBox.fill("Beacon");
  await page.getByRole("combobox", { name: "Date" }).selectOption("7d");
  await firstStartedPromise;

  // Switching Date while search #1 is in flight aborts search #1 and starts search #2.
  await page.getByRole("combobox", { name: "Date" }).selectOption("30d");
  await secondStartedPromise;
  releaseFirst();

  // Search #1 aborted, yet loading indicator must remain visible for search #2.
  await expect(page.getByText("Searching saved messages…")).toBeVisible();
  releaseSecond();
  await expect(page.locator(".search-hit")).toHaveCount(3);

  // Defect 6: rapid Next clicks while an around load is in flight must land on Match 3 (message-10).
  await page.locator(".search-hit").first().click();
  await expect(page.getByText("Match 1 of 3", { exact: true })).toBeVisible();
  await expect(page.locator("#msg-message-155")).toBeVisible();

  let holdAround80!: () => void;
  const around80Gate = new Promise<void>((r) => {
    holdAround80 = r;
  });
  let around80Started!: () => void;
  const around80StartedPromise = new Promise<void>((r) => {
    around80Started = r;
  });
  await page.route(
    `**/api/v1/conversations/${CHANNEL}/messages*`,
    async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("around") === "message-80") {
        around80Started();
        await around80Gate;
      }
      return route.fallback();
    },
  );

  const nextBtn = page.getByRole("button", { name: "Next", exact: true });
  await nextBtn.click();
  await around80StartedPromise;
  await nextBtn.click();

  await expect(page.getByText("Match 3 of 3", { exact: true })).toBeVisible();
  await expect(
    page.locator("#msg-message-10").getByText("Selected match"),
  ).toBeVisible();
  holdAround80();
  // Even after around=message-80 settles, Match 3 (message-10) must stay shown.
  await expect(page.locator("#msg-message-10")).toBeVisible();

  // Defect 3: visit Map and return while holding revalidation search; stale hits stay hidden,
  // failure shows error + Try again with no hits while keeping words and selected match.
  await openPlace(page, "Map");
  let releaseStaleCheck!: () => void;
  const staleCheckGate = new Promise<void>((r) => {
    releaseStaleCheck = r;
  });
  let staleCheckStarted!: () => void;
  const staleCheckStartedPromise = new Promise<void>((r) => {
    staleCheckStarted = r;
  });
  search.nextSearch = async (route) => {
    staleCheckStarted();
    await staleCheckGate;
    return problem(route, 503, "search_timed_out", "Search timed out.");
  };

  await openPlace(page, "Messages");
  await staleCheckStartedPromise;
  await expect(page.getByText("Searching saved messages…")).toBeVisible();
  await expect(page.locator(".search-hit")).toHaveCount(0);

  releaseStaleCheck();
  await expect(
    page.getByText(
      "Search took too long. Add more words, or narrow the person, conversation, or date.",
    ),
  ).toBeVisible();
  await expect(page.locator(".search-hit")).toHaveCount(0);
  await expect(queryBox).toHaveValue("Beacon");

  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.locator(".search-hit")).toHaveCount(3);
  await expect(page.locator(".search-hit").nth(2)).toHaveAttribute(
    "aria-current",
    "true",
  );
});

test("finishes a search that was closed while it was loading when search opens again", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.messages[CHANNEL] = [
    message(1, { sender: ridge, text: "Beacon seen from the ridge." }),
  ];

  let started!: () => void;
  const firstStarted = new Promise<void>((resolve) => {
    started = resolve;
  });
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let held = false;
  await page.route("**/api/v1/messages/search*", async (route) => {
    if (!held) {
      held = true;
      started();
      await gate;
    }
    return route.fallback();
  });

  await page.goto("/messages");
  await settled(page);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", { name: "Words", exact: true });
  await queryBox.fill("Beacon");
  await queryBox.press("Enter");
  await firstStarted;
  await page.getByRole("button", { name: "Close", exact: true }).click();
  release();

  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.locator(".search-hit")).toHaveCount(1);
  await expect(page.getByText("Searching saved messages…")).toHaveCount(0);
});

test("keeps deleted text and the selected match right when a search answers late", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.messages[DIRECT] = [];
  service.messages[CHANNEL] = [1, 2, 3].map((place) =>
    message(place, { sender: ridge, text: `Beacon number ${place}.` }),
  );
  service.list.conversations[0] = {
    ...firstConversation(service),
    unread: 0,
    read_sequence: 3,
  };

  await page.goto("/messages");
  await settled(page);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const queryBox = page.getByRole("searchbox", { name: "Words", exact: true });
  await queryBox.fill("Beacon");
  await queryBox.press("Enter");
  const hits = page.locator(".search-hit");
  await expect(hits).toHaveCount(3);
  await hits.first().click();
  await expect(page.getByText("Match 1 of 3", { exact: true })).toBeVisible();

  // The service answers before the deletion, and the answer arrives after it.
  let started!: () => void;
  const reading = new Promise<void>((resolve) => {
    started = resolve;
  });
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let answers = 0;
  await page.route("**/api/v1/messages/search*", async (route) => {
    answers += 1;
    if (answers > 1)
      return problem(route, 503, "search_timed_out", "Search timed out.");
    const messages = structuredClone(service.messages[CHANNEL]);
    started();
    await gate;
    const now = service.messages[CHANNEL];
    service.messages[CHANNEL] = messages ?? [];
    await route.fallback();
    service.messages[CHANNEL] = now ?? [];
  });
  await refreshObservations(page);
  await reading;
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.getByText("Match 2 of 3", { exact: true })).toBeVisible();
  const last = page.locator("#msg-message-3");
  await last.hover();
  await last.getByRole("button", { name: "Details", exact: true }).click();
  await last
    .getByRole("button", { name: "Delete message", exact: true })
    .click();
  await page.getByRole("button", { name: "Delete message text" }).click();
  await expect(hits).toHaveCount(2);

  release();
  await expect.poll(() => answers).toBe(2);
  await expect(hits).toHaveCount(2);
  await expect(hits.filter({ hasText: "Beacon number 3." })).toHaveCount(0);
  await expect(page.getByText("Match 1 of 2", { exact: true })).toBeVisible();
});

test("keeps the matches when deleting all messages fails", async ({ page }) => {
  await stopLiveUpdates(page);
  const { service } = await setupService(page);
  service.messages[CHANNEL] = [
    message(1, { sender: ridge, text: "Beacon seen from the ridge." }),
  ];
  await page.goto(`/messages/${CHANNEL}`);
  await settled(page);
  await page
    .locator("details.advanced > summary", {
      hasText: "Advanced: stored messages and older packets",
    })
    .click();
  await page.route("**/api/v1/message-text", (route) =>
    route.request().method() === "DELETE"
      ? problem(route, 503, "service_unavailable", "Try again later.")
      : route.fallback(),
  );
  await page.getByRole("button", { name: "Delete all messages" }).click();
  await page
    .getByRole("dialog", { name: "Delete all messages?" })
    .getByRole("button", { name: "Delete all messages" })
    .click();
  await expect(
    page.getByRole("dialog", { name: "Delete all messages?" }),
  ).toContainText("Try again later.");
  await expect(page.locator("#msg-message-1")).toContainText(
    "Beacon seen from the ridge.",
  );
});

test("passes 1440, 768, and 320 px layout, light and dark themes, reduced motion, and axe", async ({
  page,
}) => {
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
      { width: 1440, height: 900 },
      { width: 768, height: 900 },
      { width: 320, height: 640 },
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

      await openPlace(page, "Messages");
      await page.getByRole("button", { name: "Search", exact: true }).click();
      const box = page.getByRole("searchbox", { name: "Words", exact: true });
      await box.fill("bridge");
      await box.press("Enter");
      await expect(page.locator(".search-hit")).toHaveCount(3);
      await expectAccessible(page);

      if (viewport.width === 1440) {
        await page.locator(".search-hit").first().click();
        await expect(
          page.getByText("Match 1 of 3", { exact: true }),
        ).toBeVisible();
        await captureReference(
          page,
          "messages-reference",
          `search-1440-${theme}`,
          false,
        );
      }
    }
  }
});
