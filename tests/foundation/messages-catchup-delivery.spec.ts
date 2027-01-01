import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import type {
  Conversation,
  Snapshot,
} from "../../contracts/foundation-client/types.gen";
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
import { expectAccessible } from "./page-checks";
import { backLink, openPlace } from "./workspace-controls";

const signIn = renewedSignIn();
const SHOTS_DIR = "/tmp/opencode/messages-w2-shots";

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
});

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
const item = (page: Page, text: string) =>
  page.locator(".message").filter({ hasText: new RegExp(`${text}(?!\\d)`) });

async function installControlledStream(page: Page): Promise<void> {
  await page.addInitScript(() => {
    class ControlledEventSource extends EventTarget {
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onmessage: (() => void) | null = null;
      closed = false;
      constructor() {
        super();
        window.addEventListener("test:sse", (event) => {
          if (this.closed) return;
          const kind = (event as CustomEvent<string>).detail;
          this.dispatchEvent(new Event(kind));
        });
        queueMicrotask(() => {
          if (!this.closed) this.onopen?.();
        });
      }
      close(): void {
        this.closed = true;
      }
    }
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
    Object.defineProperty(window, "EventSource", {
      value: ControlledEventSource,
      configurable: true,
    });
  });
}

async function emitSse(page: Page, kind: string): Promise<void> {
  await page.evaluate((detail) => {
    window.dispatchEvent(new CustomEvent("test:sse", { detail }));
  }, kind);
}

test("shows unread badge on Messages menu across places and clears it after reading", async ({
  page,
}) => {
  await installControlledStream(page);
  const service = new MessageService();
  await service.install(page);
  await page.goto("/map");
  const nav = page.getByRole("navigation", { name: "Main", exact: true });
  const messagesLink = nav.getByRole("link", { name: /^Messages/ });
  await expect(messagesLink).toHaveAccessibleName("Messages, 2 unread");
  await expect(messagesLink.locator(".app-place-badge")).toHaveText("2");

  await openPlace(page, "Settings");
  await expect(messagesLink).toHaveAccessibleName("Messages, 2 unread");

  await openPlace(page, "Messages");
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(history(page)).toBeVisible();
  // All 2 unread messages fit on screen, so anchoring settles at the real end and marks read.
  await expect(messagesLink).toHaveAccessibleName("Messages");
  await expect(messagesLink.locator(".app-place-badge")).toHaveCount(0);
  await expect(page.locator("#unread-anchor")).toHaveText("New messages");

  await openPlace(page, "Map");
  service.receive(CHANNEL);
  await emitSse(page, "messages.changed");
  await expect(messagesLink).toHaveAccessibleName("Messages, 1 unread");
});

test("ignores non-message mesh events and reloads only on messages.changed", async ({
  page,
}) => {
  await installControlledStream(page);
  let snapshotSeq = 1;
  let messagesSeq = 1;
  let paused = false;
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as Snapshot;
    await route.fulfill({
      response,
      json: {
        ...data,
        cursor: `00000000-0000-4000-8000-000000000000:${snapshotSeq}`,
        messages_cursor: `00000000-0000-4000-8000-000000000000:${messagesSeq}`,
        transmissions_paused: paused,
      },
    });
  });

  const service = new MessageService();
  service.update(CHANNEL, { unread: 0, read_sequence: 60 });
  await service.install(page);
  await page.goto(`/messages/${CHANNEL}`);
  await expect(history(page)).toBeVisible();
  await expect.poll(() => service.senderReads).toBeGreaterThanOrEqual(1);

  const convBefore = service.conversationReads;
  const pagesBefore = service.pageReads;
  const sendersBefore = service.senderReads;

  // Non-message mesh events advance snapshot.cursor without touching messages_cursor.
  snapshotSeq = 2;
  await emitSse(page, "source.observation");
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-snapshot-cursor",
    /:2$/,
  );
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
  expect(service.conversationReads).toBe(convBefore);
  expect(service.pageReads).toBe(pagesBefore);
  expect(service.senderReads).toBe(sendersBefore);

  // Changing transmissions_paused reloads senders without reloading messages or conversations.
  snapshotSeq = 3;
  paused = true;
  service.senders.paused = true;
  await emitSse(page, "source.health");
  await expect(page.getByTestId("foundation-workspace")).toHaveAttribute(
    "data-snapshot-cursor",
    /:3$/,
  );
  await expect.poll(() => service.senderReads).toBeGreaterThan(sendersBefore);
  expect(service.conversationReads).toBe(convBefore);
  expect(service.pageReads).toBe(pagesBefore);

  // messages.changed reloads both conversations and open message pages.
  snapshotSeq = 4;
  messagesSeq = 2;
  service.receive(CHANNEL);
  await emitSse(page, "messages.changed");
  await expect.poll(() => service.pageReads).toBeGreaterThan(pagesBefore);
  await expect
    .poll(() => service.conversationReads)
    .toBeGreaterThan(convBefore);
  await expect(item(page, "Fictional report 61")).toBeVisible();
});

test("filters conversations by All, Unread, For you, and Direct without hiding previews under Draft saved", async ({
  page,
}) => {
  const service = new MessageService();
  const thirdId = "00000000-0000-7000-8000-0000000000c2";
  const third: Conversation = {
    id: thirdId,
    kind: "channel",
    channel: "Beacon Test",
    network_id: "fictional-network",
    nodes: [],
    everyone: false,
    latest_at: null,
    latest: null,
    read_sequence: 0,
    revision: 1,
    stores_text: false,
    unread: 0,
    latest_sequence: 0,
    peer_wrote_last: false,
    unread_replies_to_own: 0,
  };
  const [channelConv, directConv] = service.list.conversations;
  if (!channelConv || !directConv) throw new Error("Missing conversations");
  service.list.conversations = [
    {
      ...directConv,
      unread: 2,
      peer_wrote_last: true,
      latest_at: "2026-12-24T13:10:00Z",
      latest: {
        sender: ridge,
        outgoing: false,
        origin: "radio",
        text: "Signal jumped 6 dB here.",
        text_state: "stored",
      },
    },
    {
      ...channelConv,
      unread: 3,
      unread_replies_to_own: 1,
      latest_at: "2026-12-24T13:05:00Z",
      latest: {
        sender: valley,
        outgoing: false,
        origin: "radio",
        text: "Heading up from the north lot now.",
        text_state: "stored",
      },
    },
    third,
  ];
  service.messages[thirdId] = [];
  service.conversationPageSize = 2;
  await service.install(page);

  await page.goto("/messages");
  const list = page.locator(".messages-list");
  await expect(list.getByRole("heading", { name: "For you" })).toBeVisible();
  const directRow = list.getByRole("link", { name: /Fictional Ridge/ });
  const channelRow = list.getByRole("link", { name: /Fictional trail/ });
  await expect(directRow).toContainText("Wrote to you last");
  await expect(directRow).toContainText("Direct");
  await expect(directRow).toContainText("Signal jumped 6 dB here.");
  await expect(channelRow).toContainText("Replied to your message");
  await expect(channelRow).toContainText("Channel");

  // Load more conversations by cursor.
  await button(page, "Load more conversations").click();
  const beaconRow = list.getByRole("link", { name: /Beacon Test/ });
  await expect(beaconRow).toBeVisible();
  await expect(beaconRow).toContainText("Not saving text");
  await expect(
    list.getByRole("heading", { name: "Other conversations" }),
  ).toBeVisible();

  // Exercise all four filter chips before opening the short unread thread.
  const filters = page.getByRole("group", { name: "Filter conversations" });
  await filters.getByRole("button", { name: /^Unread \(5\)$/ }).click();
  await expect(directRow).toBeVisible();
  await expect(channelRow).toBeVisible();
  await expect(beaconRow).toHaveCount(0);

  await filters.getByRole("button", { name: /^For you \(2\)$/ }).click();
  await expect(directRow).toBeVisible();
  await expect(channelRow).toBeVisible();
  await expect(beaconRow).toHaveCount(0);

  await filters.getByRole("button", { name: "Direct", exact: true }).click();
  await expect(directRow).toBeVisible();
  await expect(channelRow).toHaveCount(0);

  await filters.getByRole("button", { name: "All", exact: true }).click();
  await expect(beaconRow).toBeVisible();

  // Save a draft and verify the real preview stays visible alongside Draft saved.
  await directRow.click();
  await composer(page).fill("Draft note for Cedar");
  await expect(directRow).toContainText("Draft saved");
  await expect(directRow).toContainText("Signal jumped 6 dB here.");

  // Verify filter-specific empty copy: Direct vs Unread and For you.
  await button(page, "Mark all read").click();
  await filters.getByRole("button", { name: /^Unread \(0\)$/ }).click();
  await expect(list.locator(".messages-filter-empty")).toHaveText(
    "All caught up.",
  );
  await filters.getByRole("button", { name: /^For you \(0\)$/ }).click();
  await expect(list.locator(".messages-filter-empty")).toHaveText(
    "All caught up.",
  );

  service.list.conversations = service.list.conversations.filter(
    (entry) => entry.kind !== "direct",
  );
  await page.goto("/messages");
  await page
    .getByRole("group", { name: "Filter conversations" })
    .getByRole("button", { name: "Direct", exact: true })
    .click();
  await expect(
    page.locator(".messages-list .messages-filter-empty"),
  ).toHaveText("No direct conversations yet.");
});

test("marks read automatically when all unread messages fit on screen, keeps long unread threads unread until end or Mark read, and steps via Next unread and Mark all read", async ({
  page,
}) => {
  const service = new MessageService();
  // Direct has 20 unread messages (taller than the scroll viewport); channel has 20 unread too.
  service.messages[DIRECT] = Array.from({ length: 20 }, (_, index) =>
    message(index + 1, {
      sequence: 61 + index,
      text: `Direct check ${index + 1}`,
    }),
  );
  service.update(CHANNEL, {
    unread: 20,
    read_sequence: 40,
    latest_at: "2026-12-24T13:10:00Z",
  });
  service.update(DIRECT, {
    unread: 20,
    read_sequence: 0,
    peer_wrote_last: true,
    latest_at: "2026-12-24T13:05:00Z",
  });
  await service.install(page);

  await page.goto(`/messages/${CHANNEL}`);
  await expect(
    page.getByRole("button", { name: "Search this conversation", exact: true }),
  ).toBeVisible();
  await expect(page.locator("#unread-anchor")).toHaveText(
    "New messages (20) since you last read",
  );
  await expect(page.locator(".messages-catchup")).toContainText(
    "20 unread messages",
  );
  expect(service.writes.filter((w) => w.call === "read")).toEqual([]);

  // Next unread jumps straight to the other unread conversation, also taller than viewport.
  await button(page, "Next unread").click();
  await expect(page).toHaveURL(`/messages/${DIRECT}`);
  await expect(page.locator("#unread-anchor")).toHaveText(
    "New messages (20) since you last read",
  );
  expect(service.writes.filter((w) => w.call === "read")).toEqual([]);

  // Mark read sends latest_sequence (80) for the direct conversation and keeps divider while open.
  await button(page, "Mark read").click();
  await expect
    .poll(() => service.writes.filter((w) => w.call === "read"))
    .toEqual([{ call: "read", body: { sequence: 80 }, key: undefined }]);
  await expect(composer(page)).toBeFocused();
  await expect(page.locator("#unread-anchor")).toHaveText("New messages");

  // Mark all read sends PUT /conversations/read with up_to_sequence = max_sequence (80).
  await button(page, "Mark all read").click();
  await expect
    .poll(() => service.writes.filter((w) => w.call === "mark all read"))
    .toEqual([
      { call: "mark all read", body: { up_to_sequence: 80 }, key: undefined },
    ]);
  await expect(button(page, "Mark all read")).toBeDisabled();
});

test("saves reading position only while one page is loaded and opens at the end after loading earlier pages", async ({
  page,
}) => {
  const service = new MessageService();
  service.update(CHANNEL, { unread: 0, read_sequence: 60 });
  service.update(DIRECT, { unread: 0, read_sequence: 1 });
  await service.install(page);

  await page.goto(`/messages/${CHANNEL}`);
  await expect(item(page, "Fictional report 60")).toBeInViewport();
  // Scroll up within the first page (depth === 1).
  await item(page, "Fictional report 25").scrollIntoViewIfNeeded();
  const savedTop = await history(page).evaluate((el) => el.scrollTop);
  expect(savedTop).toBeGreaterThan(0);

  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  await expect(item(page, "Fictional report 1")).toBeVisible();
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(item(page, "Fictional report 25")).toBeInViewport();

  // Load an earlier page (depth === 2), leave while scrolled up, and verify return opens at the end.
  await history(page).evaluate((el) => {
    el.scrollTop = 0;
  });
  await button(page, "Earlier messages").click();
  await expect(item(page, "Fictional report 5")).toHaveCount(1);
  await item(page, "Fictional report 5").scrollIntoViewIfNeeded();

  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  await expect(item(page, "Fictional report 1")).toBeVisible();
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(item(page, "Fictional report 60")).toBeInViewport();
});

test("loads >50 unread messages via anchor=unread and pages newer to live end before marking read", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[CHANNEL] = Array.from({ length: 70 }, (_, index) =>
    message(index + 1),
  );
  service.update(CHANNEL, { read_sequence: 5, unread: 65 });
  await service.install(page);

  const pageRequests: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes(`/conversations/${CHANNEL}/messages`))
      pageRequests.push(req.url());
  });

  await page.goto(`/messages/${CHANNEL}`);
  await expect(page.locator("#unread-anchor")).toHaveText(
    "New messages (65) since you last read",
  );
  await expect(page.locator(".messages-catchup")).toContainText(
    "65 unread messages",
  );
  expect(pageRequests[0]).toContain("anchor=unread");
  // Message 6 is first unread; 70 is not loaded yet because next_after is set.
  await expect(item(page, "Fictional report 6")).toBeVisible();
  await expect(item(page, "Fictional report 70")).toHaveCount(0);
  await expect(button(page, "Newer messages")).toBeVisible();
  expect(service.writes.filter((w) => w.call === "read")).toEqual([]);

  // Even scrolling to the bottom of this partial window does not mark read while newer messages exist.
  await history(page).evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect(button(page, "Newer messages")).toBeInViewport();
  expect(service.writes.filter((w) => w.call === "read")).toEqual([]);

  // Load newer messages until the real end, then scroll to the real end.
  await button(page, "Newer messages").click();
  await expect(item(page, "Fictional report 70")).toHaveCount(1);
  await expect(button(page, "Newer messages")).toHaveCount(0);
  // Still unread until the reader actually reaches the real end.
  expect(service.writes.filter((w) => w.call === "read")).toEqual([]);

  await history(page).evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect
    .poll(() => service.writes.filter((w) => w.call === "read"))
    .toEqual([{ call: "read", body: { sequence: 70 }, key: undefined }]);
});

test("keeps an open part around an older message still on a live change without joining it with the newest page, and Go to newest returns to the end", async ({
  page,
}) => {
  await installControlledStream(page);
  const service = new MessageService();
  service.messages[CHANNEL] = Array.from({ length: 80 }, (_, index) =>
    message(index + 1),
  );
  service.update(CHANNEL, { read_sequence: 9, unread: 71 });
  await service.install(page);

  await page.goto(`/messages/${CHANNEL}`);
  await expect(item(page, "Fictional report 10")).toBeVisible();
  await expect(button(page, "Newer messages")).toBeVisible();
  await expect(item(page, "Fictional report 80")).toHaveCount(0);

  const beforeTop = await history(page).evaluate((el) => el.scrollTop);
  const anchorBoxBefore = await item(page, "Fictional report 10").boundingBox();

  // Live change arrives with new message 81 while viewing the older part around message 10.
  service.receive(CHANNEL);
  const pageReadsBefore = service.pageReads;
  await emitSse(page, "messages.changed");
  await expect.poll(() => service.pageReads).toBeGreaterThan(pageReadsBefore);

  // Neither moves the reader nor joins the older part with the newest page.
  await expect(item(page, "Fictional report 81")).toHaveCount(0);
  await expect(item(page, "Fictional report 80")).toHaveCount(0);
  await expect(button(page, "Newer messages")).toBeVisible();
  const afterTop = await history(page).evaluate((el) => el.scrollTop);
  expect(Math.abs(afterTop - beforeTop)).toBeLessThanOrEqual(2);
  expect(await item(page, "Fictional report 10").boundingBox()).toEqual(
    anchorBoxBefore,
  );

  // Go to newest returns cleanly to the live end.
  await button(page, "Go to newest").click();
  await expect(item(page, "Fictional report 81")).toBeInViewport();
  await expect(button(page, "Newer messages")).toHaveCount(0);
});

test("does not scroll the list when a reaction is sent", async ({ page }) => {
  const service = new MessageService();
  service.update(CHANNEL, { read_sequence: 60, unread: 0 });
  await service.install(page);

  await page.goto(`/messages/${CHANNEL}`);
  await expect(item(page, "Fictional report 60")).toBeInViewport();
  // Scroll up to message 20 so any unexpected scroll-to-bottom is unmistakable.
  const target = item(page, "Fictional report 20");
  await target.scrollIntoViewIfNeeded();
  const topBefore = await history(page).evaluate((el) => el.scrollTop);
  expect(topBefore).toBeGreaterThan(0);

  await target.hover();
  await target.getByRole("button", { name: "React", exact: true }).click();
  await target
    .getByRole("button", { name: "Send reaction: Thumbs up" })
    .click();
  await expect(
    target.getByRole("button", { name: "👍, 1 reaction, includes yours" }),
  ).toBeVisible();

  const topAfter = await history(page).evaluate((el) => el.scrollTop);
  expect(Math.abs(topAfter - topBefore)).toBeLessThanOrEqual(4);
});

test("distinguishes Handed to radio from Sent and Delivered, hides Cancel when can_cancel is false, and expands What happened trace", async ({
  page,
}) => {
  const service = new MessageService();
  const oldTime = "2026-12-24T12:00:00Z";
  const deadlinePassed = "2026-12-24T12:02:00Z";
  service.messages[CHANNEL] = [
    message(1, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Channel status check",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-ch-dispatched",
        state: "dispatched",
        queued_at: oldTime,
        dispatched_at: oldTime,
        response_deadline: deadlinePassed,
        can_cancel: false,
      }),
    }),
    message(10, {
      id: "rx-no-cancel",
      sender: radio,
      at: oldTime,
      origin: "web",
      outgoing: true,
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-rx-no-cancel",
        state: "waiting",
        queued_at: oldTime,
        can_cancel: false,
      }),
    }),
    message(11, {
      id: "rx-can-cancel",
      sender: radio,
      at: oldTime,
      origin: "web",
      outgoing: true,
      text: "❤️",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-rx-can-cancel",
        state: "waiting",
        queued_at: oldTime,
        can_cancel: true,
      }),
    }),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Waiting without cancel permission",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-no-cancel",
        state: "waiting",
        queued_at: oldTime,
        can_cancel: false,
      }),
    }),
    message(3, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Waiting with cancel permission",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-can-cancel",
        state: "waiting",
        queued_at: oldTime,
        can_cancel: true,
      }),
    }),
  ];
  service.messages[DIRECT] = [
    message(1, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Direct no confirmation",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-no-confirm",
        state: "no_confirmation",
        queued_at: oldTime,
        dispatched_at: oldTime,
        response_deadline: deadlinePassed,
        can_cancel: false,
        evidence: [
          {
            kind: "routing_error",
            at: "2026-12-24T12:00:45Z",
            source_id: "fictional-radio",
            source_name: "Fictional radio",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: "max_retransmit",
          },
        ],
      }),
    }),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Direct delivered",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-delivered",
        state: "delivered",
        queued_at: oldTime,
        dispatched_at: oldTime,
        can_cancel: false,
        evidence: [
          {
            kind: "routing_ack",
            at: "2026-12-24T12:00:05Z",
            source_id: "fictional-radio",
            source_name: "Fictional radio",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: null,
          },
        ],
      }),
    }),
  ];
  service.list.conversations = service.list.conversations.map((entry) => ({
    ...entry,
    unread: 0,
  }));
  await service.install(page);

  await page.goto(`/messages/${CHANNEL}`);
  const dispatchedMsg = item(page, "Channel status check");
  await expect(dispatchedMsg).toContainText("Handed to radio");
  // Normal deliveries stay quiet: no inline delivery row or What happened button below.
  await expect(dispatchedMsg.locator(".message-delivery")).toHaveCount(0);
  await expect(
    dispatchedMsg.getByRole("button", { name: "What happened", exact: true }),
  ).toHaveCount(0);
  await expect(
    dispatchedMsg.getByRole("button", { name: /Edit and send|Send again/ }),
  ).toHaveCount(0);

  // One click on Details shows the explanation and chronological steps without a second button.
  await dispatchedMsg.hover();
  const chDetailsBtn = dispatchedMsg.getByRole("button", {
    name: "Details",
    exact: true,
  });
  await chDetailsBtn.click();
  const chDetails = dispatchedMsg.getByRole("region", {
    name: "Message details",
  });
  await expect(chDetails).toContainText("Handed to radio");
  await expect(chDetails).toContainText(
    "Fictional radio has the message. No other radio reported hearing it, so BunnyUI cannot tell whether it went out.",
  );
  await expect(chDetails).toContainText("Queued in BunnyUI");
  await expect(chDetails).toContainText("Handed to Fictional radio");
  await expect(chDetails).toContainText("Confirmation window ended");
  await page.keyboard.press("Escape");
  await expect(chDetails).toHaveCount(0);
  await expect(chDetailsBtn).toBeFocused();

  // Reaction Cancel also depends strictly on delivery.can_cancel.
  await dispatchedMsg
    .getByRole("button", { name: "👍, 1 reaction, includes yours" })
    .click();
  await expect(
    dispatchedMsg
      .getByRole("region", { name: "👍 Who reacted" })
      .getByRole("button", { name: "Cancel", exact: true }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");
  await dispatchedMsg
    .getByRole("button", { name: "❤️, 1 reaction, includes yours" })
    .click();
  await expect(
    dispatchedMsg
      .getByRole("region", { name: "❤️ Who reacted" })
      .getByRole("button", { name: "Cancel", exact: true }),
  ).toHaveCount(1);
  await page.keyboard.press("Escape");

  // Cancel appears ONLY when can_cancel is true.
  await expect(
    item(page, "Waiting without cancel permission").getByRole("button", {
      name: "Cancel",
      exact: true,
    }),
  ).toHaveCount(0);
  await expect(
    item(page, "Waiting with cancel permission").getByRole("button", {
      name: "Cancel",
      exact: true,
    }),
  ).toHaveCount(1);

  // Open direct conversation: Delivered stays quiet with trace in Details; no_confirmation has inline What happened.
  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  const deliveredMsg = item(page, "Direct delivered");
  await expect(deliveredMsg).toContainText("Delivered");
  await expect(deliveredMsg.locator(".message-delivery")).toHaveCount(0);
  await deliveredMsg.hover();
  const deliveredDetailsBtn = deliveredMsg.getByRole("button", {
    name: "Details",
    exact: true,
  });
  await deliveredDetailsBtn.click();
  const deliveredDetails = deliveredMsg.getByRole("region", {
    name: "Message details",
  });
  await expect(deliveredDetails).toContainText("Queued in BunnyUI");
  await expect(deliveredDetails).toContainText("Handed to Fictional radio");
  await expect(deliveredDetails).toContainText("Confirmed by Fictional Ridge");
  await page.keyboard.press("Escape");
  await expect(deliveredDetails).toHaveCount(0);
  await expect(deliveredDetailsBtn).toBeFocused();

  const unconfirmed = item(page, "Direct no confirmation");
  await unconfirmed
    .getByRole("button", { name: "What happened", exact: true })
    .click();
  const trace = unconfirmed.getByRole("region", { name: "What happened" });
  await expect(trace).toContainText("Queued in BunnyUI");
  await expect(trace).toContainText("Handed to Fictional radio");
  await expect(trace).toContainText("Radio stopped retrying");
  await expect(trace).toContainText("code: max_retransmit");
  await expect(trace).toContainText("Confirmation window ended");

  // Escape closes trace and restores focus to What happened button.
  await page.keyboard.press("Escape");
  await expect(trace).toHaveCount(0);
  await expect(
    unconfirmed.getByRole("button", { name: "What happened", exact: true }),
  ).toBeFocused();
});

test("loads refused message via Edit and send again and warns before Send again as new on no_confirmation and unknown", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[DIRECT] = [
    message(1, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Bring the spare adapter",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-refused",
        state: "refused",
        reason: "duty_cycle_limit",
        can_cancel: false,
      }),
    }),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Did you spot the red buoy?",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-noconfirm",
        state: "no_confirmation",
        can_cancel: false,
      }),
    }),
    message(3, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Connection dropped mid-send",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-unknown",
        state: "unknown",
        can_cancel: false,
      }),
    }),
  ];
  service.list.conversations = service.list.conversations.map((entry) => ({
    ...entry,
    unread: 0,
  }));
  await service.install(page);

  await page.goto(`/messages/${DIRECT}`);
  const refused = item(page, "Bring the spare adapter");
  await expect(refused).toContainText(
    "This radio reached its airtime limit. BunnyUI pauses it for 5 minutes, then you can send the message again.",
  );
  await refused
    .getByRole("button", { name: "Edit and send again", exact: true })
    .click();
  await expect(composer(page)).toHaveValue("Bring the spare adapter");
  await expect(composer(page)).toBeFocused();
  await expect(page.locator(".messages-retry-banner")).toContainText(
    "Editing a message that did not leave the radio.",
  );

  // Send again as new shows inline duplicate warning first; Keep as is restores focus.
  const noConfirm = item(page, "Did you spot the red buoy?");
  const sendAgainBtn = noConfirm.getByRole("button", {
    name: "Send again as new",
    exact: true,
  });
  await sendAgainBtn.click();
  const warn = noConfirm.getByRole("region", {
    name: "Duplicate message warning",
  });
  await expect(warn).toContainText(
    "Fictional Ridge may already have received this. Sending again transmits a second message.",
  );
  await warn.getByRole("button", { name: "Keep as is", exact: true }).click();
  await expect(warn).toHaveCount(0);
  await expect(sendAgainBtn).toBeFocused();

  // Confirming on unknown loads into composer with duplicate-risk banner.
  const unknown = item(page, "Connection dropped mid-send");
  await unknown
    .getByRole("button", { name: "Send again as new", exact: true })
    .click();
  await unknown
    .getByRole("region", { name: "Duplicate message warning" })
    .getByRole("button", { name: "Edit and send again", exact: true })
    .click();
  await expect(composer(page)).toHaveValue("Connection dropped mid-send");
  await expect(composer(page)).toBeFocused();
  await expect(page.locator(".messages-retry-banner")).toContainText(
    "Sending again transmits a second message.",
  );
});

test("renders desktop side-by-side split at 1440 px and 768 px, single-pane full-height sheet at 320 px, in light and dark themes with reduced motion and axe", async ({
  page,
}) => {
  mkdirSync(SHOTS_DIR, { recursive: true });
  const service = new MessageService();
  const [channelConv, directConv] = service.list.conversations;
  if (!channelConv || !directConv) throw new Error("Missing conversations");
  service.list.conversations = [
    {
      ...directConv,
      unread: 2,
      read_sequence: 0,
      peer_wrote_last: true,
      latest_at: "2026-12-24T13:10:00Z",
      latest: {
        sender: ridge,
        outgoing: false,
        origin: "radio",
        text: "Signal jumped 6 dB here.",
        text_state: "stored",
      },
    },
    {
      ...channelConv,
      unread: 12,
      read_sequence: 48,
      unread_replies_to_own: 1,
      latest_at: "2026-12-24T13:05:00Z",
      latest: {
        sender: valley,
        outgoing: false,
        origin: "radio",
        text: "Heading up from the north lot now.",
        text_state: "stored",
      },
    },
  ];
  service.messages[DIRECT] = [
    message(1, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Reached the north trailhead.",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-s0",
        state: "delivered",
        queued_at: "2026-12-24T12:00:00Z",
        dispatched_at: "2026-12-24T12:00:02Z",
        can_cancel: false,
        evidence: [
          {
            kind: "routing_ack",
            at: "2026-12-24T12:00:05Z",
            source_id: "fictional-radio",
            source_name: "Fictional radio",
            gateway_id: null,
            gateway_name: null,
            via_mqtt: false,
            self_origin: false,
            error_code: null,
          },
        ],
      }),
    }),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "Bring the spare coax adapter.",
      receptions: [],
      delivery: delivery({
        command_id: "cmd-s2",
        state: "refused",
        reason: "duty_cycle_limit",
        can_cancel: false,
      }),
    }),
    message(3, {
      sender: ridge,
      outgoing: false,
      text: "Signal jumped 6 dB here.",
      verified: true,
    }),
  ];
  await service.install(page);

  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({
      colorScheme: scheme,
      reducedMotion: scheme === "dark" ? "reduce" : "no-preference",
    });

    // Desktop 1440 px: split layout with list beside open thread.
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`/messages/${CHANNEL}`);
    await expect(history(page)).toBeVisible();
    const listBox = await page.locator(".messages-list").boundingBox();
    const threadBox = await page.locator(".messages-thread").boundingBox();
    if (!listBox || !threadBox) throw new Error("Expected both split panes");
    expect(listBox.x + listBox.width).toBeLessThanOrEqual(threadBox.x + 1);
    await expectAccessible(page);
    await page.screenshot({ path: `${SHOTS_DIR}/desk-1440-${scheme}.png` });

    // Delivery view at 1440 px with normally delivered own message Details open.
    await page.getByRole("link", { name: /Fictional Ridge/ }).click();
    const delivered = item(page, "Reached the north trailhead.");
    await expect(delivered).toBeVisible();
    await delivered.hover();
    await delivered
      .getByRole("button", { name: "Details", exact: true })
      .click();
    await expect(
      delivered.getByRole("region", { name: "Message details" }),
    ).toContainText("Confirmed by Fictional Ridge");
    await expectAccessible(page);
    await page.screenshot({ path: `${SHOTS_DIR}/delivery-1440-${scheme}.png` });

    // Tablet 768 px: split layout holds without clipping or horizontal scroll.
    await page.setViewportSize({ width: 768, height: 900 });
    await expect(page.locator(".messages-list")).toBeVisible();
    await expect(page.locator(".messages-thread")).toBeVisible();
    await expectAccessible(page);
    await page.screenshot({ path: `${SHOTS_DIR}/tablet-768-${scheme}.png` });

    // Phone 320 px: single pane, full-height sheet, Search this conversation header, Back link returns to list.
    await page.setViewportSize({ width: 320, height: 700 });
    await expect(page.locator(".messages-thread")).toBeVisible();
    await expect(page.locator(".messages-list")).toBeHidden();
    await expect(backLink(page)).toHaveText("Messages");
    await expectAccessible(page);
    await page.screenshot({
      path: `${SHOTS_DIR}/phone-320-thread-${scheme}.png`,
    });

    await backLink(page).click();
    await expect(page.locator(".messages-list")).toBeVisible();
    await expect(page.locator(".app-panel")).toHaveClass(/app-panel-tall/);
    await expectAccessible(page);
    await page.screenshot({
      path: `${SHOTS_DIR}/phone-320-list-${scheme}.png`,
    });
  }
});
