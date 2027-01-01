import { randomBytes, randomUUID } from "node:crypto";
import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import type {
  ConversationList,
  DeliveryState,
  Workspace,
} from "../../contracts/foundation-client/types.gen";
import { EPOCH, SendingPause, turnOnSending } from "./commands-mock";
import {
  allowReauthentication,
  fixtureMetadata,
  reauthenticate,
  renewedSignIn,
  signInFixture,
} from "./fixture-auth";
import {
  CHANNEL,
  DIRECT,
  delivery,
  job,
  MessageService,
  message,
  radio,
  ridge,
  valley,
} from "./messages-mock";
import {
  captureReference,
  expectAccessible,
  withPermissions,
} from "./page-checks";
import { problem } from "./rules-mock";
import {
  backLink,
  clearCenter,
  openDetails,
  openPlace,
  refreshObservations,
  selectionPanel,
  stopLiveUpdates,
} from "./workspace-controls";

const signIn = renewedSignIn();
const name = `Fictional ${randomUUID().slice(0, 8)}`;

test.beforeAll(async ({ request }) => {
  await signInFixture(request);
  const write = (data: object) => ({
    headers: {
      Origin: fixtureMetadata.origin,
      "Idempotency-Key": randomUUID(),
    },
    data,
  });
  const created = await request.post(
    "/api/v1/networks",
    write({ name: `${name} network` }),
  );
  expect(created.ok()).toBe(true);
  const { id } = (await created.json()) as { id: string };
  const saved = await request.put(
    `/api/v1/networks/${id}/channels`,
    write({ name, key: randomBytes(16).toString("base64") }),
  );
  expect(saved.ok()).toBe(true);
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
/** The text cannot go on with a digit: "report 1" is not "report 10". */
const item = (page: Page, text: string) =>
  page.locator(".message").filter({ hasText: new RegExp(`${text}(?!\\d)`) });
const announced = (page: Page) =>
  page.locator(".messages-composer [role='status']");
const capture = (page: Page, name: string, fullPage = true): Promise<void> =>
  captureReference(page, "messages-reference", name, fullPage);

/** The keyboard keeps a place on the page after a control went away. */
const expectFocus = (page: Page, target: Locator): Promise<void> =>
  test.step("focus stays on a usable control", async () => {
    await expect(target).toBeFocused();
    await expect(page.locator("body")).not.toBeFocused();
  });
async function press(target: Locator): Promise<void> {
  await target.focus();
  await target.press("Enter");
}
async function openAdvanced(
  page: Page,
  scope: "list" | "thread" = "thread",
): Promise<Locator> {
  const container =
    scope === "list"
      ? page.locator(".messages-list")
      : page.locator(".messages-thread");
  const advanced = container.locator("details.advanced").filter({
    has: page.getByText(/^Advanced: (stored|saving)/),
  });
  await openDetails(advanced);
  return advanced;
}
/** A section inside `Advanced` of the Messages page. */
async function openSection(page: Page, name: string): Promise<Locator> {
  const section = (await openAdvanced(page, "list")).getByRole("region", {
    name,
    exact: true,
  });
  await expect(section).toBeVisible();
  return section;
}
/** A promise that a test resolves, to hold an answer back. */
function gate(): { held: Promise<void>; release: () => void } {
  let release = (): void => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { held, release };
}

/** A real change, which makes the real service tell every open screen to read again. */
async function announcer(
  request: APIRequestContext,
): Promise<() => Promise<void>> {
  await signInFixture(request);
  const write = (data: object) => ({
    headers: {
      Origin: fixtureMetadata.origin,
      "Idempotency-Key": randomUUID(),
    },
    data,
  });
  const created = await request.post(
    "/api/v1/networks",
    write({ name: `Fictional ${randomUUID().slice(0, 8)}` }),
  );
  const { id } = (await created.json()) as { id: string };
  let storeDirect = true;
  return async () => {
    const { policies } = (await (
      await request.get("/api/v1/conversations")
    ).json()) as ConversationList;
    const policy = policies.find((entry) => entry.network_id === id);
    storeDirect = !storeDirect;
    const saved = await request.put(
      `/api/v1/message-policies/${id}`,
      write({ store_direct: storeDirect, revision: policy?.revision }),
    );
    expect(saved.ok()).toBe(true);
  };
}

async function openConversation(
  page: Page,
  service: MessageService,
  id = CHANNEL,
): Promise<void> {
  await service.install(page);
  await page.goto(`/messages/${id}`);
  await expect(history(page)).toBeVisible();
}

test("reads a channel to its end and loads earlier messages in place", async ({
  page,
}) => {
  const service = new MessageService();
  await service.install(page);
  await page.goto("/nodes");
  await openPlace(page, "Messages");
  await expect(page.locator("h1#page-heading")).toBeFocused();
  await expect(page).toHaveTitle("Messages · BunnyUI");
  const channel = page.getByRole("link", { name: /Fictional trail/ });
  await expect(channel).toContainText("2 new");
  await channel.click();
  await expect(page.locator("h1#page-heading")).toBeFocused();
  await expect(page.locator("h1#page-heading")).toHaveText("Fictional trail");
  await expect(page.locator(".messages-new")).toHaveText("New messages");
  await expect(item(page, "Fictional report 60")).toBeInViewport();
  await expect
    .poll(() => service.writes)
    .toEqual([{ call: "read", body: { sequence: 60 }, key: undefined }]);
  await expect(channel).not.toContainText(" new");
  await capture(page, "channel-1440");
  await expectAccessible(page);

  const oldest = item(page, "Fictional report 11");
  await expect(item(page, "Fictional report 9")).toHaveCount(0);
  await history(page).focus();
  await page.keyboard.press("Home");
  await expect(oldest).toBeInViewport();
  await button(page, "Earlier messages").click();
  await expect(item(page, "Fictional report 9")).toHaveCount(1);
  await expect(oldest).toBeInViewport();
  await expect(button(page, "Earlier messages")).toHaveCount(0);
  await expect(history(page)).toBeFocused();
  await press(button(page, "Go to newest"));
  await expect(item(page, "Fictional report 60")).toBeInViewport();
  await expectFocus(page, history(page));
});

test("sends once, keeps a draft across pages, and shows what became of it", async ({
  page,
}) => {
  const service = new MessageService();
  await openConversation(page, service, DIRECT);
  await expect(item(page, "Fictional report 1")).toContainText(
    "Verified sender",
  );
  await composer(page).fill("On my way 👍");
  await openPlace(page, "Map");
  await openPlace(page, "Messages");
  const conversation = page.getByRole("link", { name: /Fictional Ridge/ });
  await expect(conversation).toContainText("Draft saved");
  await conversation.click();
  await expect(composer(page)).toHaveValue("On my way 👍");

  // The answer is lost, so the second attempt has the key of the first one.
  service.nextSend = (route) => route.abort("connectionreset");
  await button(page, "Send").click();
  await expect(page.locator(".messages-composer [role='alert']")).toHaveText(
    /\S/,
  );
  await expect(composer(page)).toHaveValue("On my way 👍");
  service.senders.epoch = "another-restore";
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await conversation.click();
  await button(page, "Send").click();
  await expect(announced(page)).toHaveText("Message queued.");
  await expect(composer(page)).toHaveValue("");
  const [first, second] = service.sent();
  expect(second).toEqual(first);
  expect(first?.key).toBeTruthy();
  const own = item(page, "On my way");
  await expect(own).toContainText("Waiting to be sent");
  await press(own.getByRole("button", { name: "Cancel", exact: true }));
  await expect(own).toContainText("Canceled");
  await expectFocus(page, history(page));

  // An equal text is another message.
  await composer(page).fill("On my way 👍");
  // The buttons for what goes into the text stand between the field and Send.
  for (let stop = 0; stop < 3; stop += 1) await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: /^Send\b/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(announced(page)).toHaveText("Message queued.");
  expect(service.sent()[2]?.key).not.toBe(first?.key);
});

test("clears only the draft that left when the person moved on", async ({
  page,
}) => {
  const service = new MessageService();
  await openConversation(page, service, DIRECT);
  const { held, release } = gate();
  service.nextSend = async (route) => {
    await held;
    await service.accept(route);
  };
  await composer(page).fill("For the ridge");
  await button(page, "Send").click();
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await composer(page).fill("For the trail");
  release();
  await expect.poll(() => service.sent().length).toBe(1);
  await expect(composer(page)).toHaveValue("For the trail");
  await expect(item(page, "For the ridge")).toHaveCount(0);
  await expect(page.getByRole("link", { name: /Draft saved/ })).toHaveCount(1);
  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  await expect(item(page, "For the ridge")).toBeVisible();
  await expect(composer(page)).toHaveValue("");
});

test("replies and sends a tapback with the keyboard", async ({ page }) => {
  const service = new MessageService();
  service.messages[DIRECT] = [message(1), message(2, { sender: valley })];
  await openConversation(page, service, DIRECT);
  const first = item(page, "Fictional report 1").first();
  const toolbar = first.getByRole("toolbar", {
    name: "Actions for message from Fictional Ridge",
  });
  const react = toolbar.getByRole("button", { name: "React", exact: true });
  const reply = toolbar.getByRole("button", { name: "Reply", exact: true });
  await react.focus();
  await page.keyboard.press("ArrowRight");
  await expect(reply).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(composer(page)).toBeFocused();
  await expect(page.locator(".messages-reply")).toContainText(
    "Replying to Fictional Ridge",
  );
  await press(button(page, "Remove reply"));
  await expect(page.locator(".messages-reply")).toHaveCount(0);
  await expectFocus(page, composer(page));
  await react.focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await page.keyboard.type("Understood");
  await button(page, "Send reply").click();
  await expect(
    item(page, "Understood").getByRole("button", {
      name: /^Reply to Fictional Ridge, .*Fictional report 1$/,
    }),
  ).toBeVisible();
  await expect(page.locator(".messages-reply")).toHaveCount(0);

  // A second press while the first one is on its way sends nothing.
  await press(react);
  const thumbsUp = first.getByRole("button", {
    name: "Send reaction: Thumbs up",
  });
  const { held, release } = gate();
  service.nextSend = async (route) => {
    await held;
    await service.accept(route);
  };
  await press(thumbsUp);
  await expect(thumbsUp).toBeDisabled();
  await thumbsUp.dispatchEvent("click");
  release();
  const pill = first.getByRole("button", {
    name: "👍, 1 reaction, includes yours",
  });
  await expect(pill).toBeVisible();
  expect(service.writes.filter((write) => write.call === "send")).toMatchObject(
    [
      { body: { text: "Understood", reply_to: "message-1", tapback: false } },
      { body: { text: "👍", reply_to: "message-1", tapback: true } },
    ],
  );
  await expectAccessible(page);

  await press(pill);
  const who = first.getByRole("region", { name: "👍 Who reacted" });
  await expect(who).toContainText("Fictional radio (you)");
  await expect(who).toContainText("Waiting to be sent");
  await press(who.getByRole("button", { name: "Cancel", exact: true }));
  await expect(pill).toHaveCount(0);
  await expectFocus(page, history(page));

  // The answer is lost, so the second attempt is the same request.
  service.nextSend = (route) => route.abort("connectionreset");
  await press(react);
  const heart = first.getByRole("button", { name: "Send reaction: Heart" });
  await press(heart);
  await expect.poll(() => service.sent().length).toBe(3);
  await expect(heart).toBeEnabled();
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  service.senders.epoch = "another-restore";
  await page.getByRole("link", { name: /Fictional Ridge/ }).click();
  await press(react);
  await press(heart);
  await expect.poll(() => service.sent().length).toBe(4);
  expect(service.sent()[3]).toEqual(service.sent()[2]);
});

test("explains a tapback that may not have left", async ({ page }) => {
  const service = new MessageService();
  service.messages[DIRECT] = [
    message(1),
    message(2, {
      sender: radio,
      outgoing: true,
      origin: "web",
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      receptions: [],
      delivery: delivery({
        command_id: "command-2",
        state: "unknown",
        changed_at: "2026-12-24T12:30:00Z",
      }),
    }),
  ];
  await openConversation(page, service, DIRECT);
  const pill = page.getByRole("button", {
    name: "👍, 1 reaction, includes yours",
  });
  await pill.click();
  const who = page.getByRole("region", { name: "👍 Who reacted" });
  await expect(who).toContainText("BunnyUI does not send it again");
  await expect(
    who.getByRole("button", { name: "Cancel", exact: true }),
  ).toHaveCount(0);
});

test("loads what an expired session refused after the person signs in", async ({
  page,
}) => {
  const service = new MessageService();
  let expired = true;
  await allowReauthentication(page);
  await service.install(page);
  for (const path of ["conversations", "conversations/*/messages*"])
    await page.route(`**/api/v1/${path}`, (route) =>
      expired
        ? problem(route, 401, "auth_required", "Sign in again.")
        : route.fallback(),
    );
  await page.goto(`/messages/${CHANNEL}`);
  await expect(
    page.getByRole("dialog", { name: "Sign in to continue" }),
  ).toBeVisible();
  expired = false;
  await reauthenticate(page);
  await expect(item(page, "Fictional report 60")).toBeVisible();
  await expect(
    page.getByRole("link", { name: /Fictional trail/ }),
  ).toBeVisible();
});

test("keeps new messages unread while the conversation panel is hidden", async ({
  page,
  request,
}) => {
  const service = new MessageService();
  const announce = await announcer(request);
  await openConversation(page, service);
  const reads = () =>
    service.writes
      .filter(({ call }) => call === "read")
      .map(({ body }) => body);
  await expect.poll(reads).toEqual([{ sequence: 60 }]);
  await button(page, "Hide menu").click();
  service.receive(CHANNEL);
  await announce();
  await expect(item(page, "Fictional report 61")).toHaveCount(1);
  await expect(item(page, "Fictional report 61")).toBeHidden();
  expect(reads()).toEqual([{ sequence: 60 }]);
  await button(page, "Show menu").click();
  await expect(item(page, "Fictional report 61")).toBeInViewport();
  await expect.poll(reads).toEqual([{ sequence: 60 }, { sequence: 61 }]);
});

test("shares the read position between two sessions", async ({
  browser,
  page,
  request,
}) => {
  const service = new MessageService();
  const announce = await announcer(request);
  const other = await browser.newContext({
    baseURL: fixtureMetadata.origin,
  });
  try {
    await other.addCookies((await request.storageState()).cookies);
    const second = await other.newPage();
    await service.install(second);
    await second.goto("/messages");
    const listed = second.getByRole("link", { name: /Fictional trail/ });
    await expect(listed).toContainText("2 new");

    await openConversation(page, service);
    await expect
      .poll(() => service.writes.filter((write) => write.call === "read"))
      .toHaveLength(1);
    await announce();
    await expect(listed).not.toContainText(" new");

    // The first session scrolls up while its position is still on the way.
    const { held, release } = gate();
    service.holdRead = held;
    service.receive(CHANNEL);
    await announce();
    await expect(item(page, "Fictional report 61")).toBeInViewport();
    await expect
      .poll(() => service.writes.at(-1)?.body)
      .toEqual({ sequence: 61 });
    await history(page).focus();
    await page.keyboard.press("Home");
    await expect(item(page, "Fictional report 61")).not.toBeInViewport();
    service.receive(CHANNEL);
    await announce();
    await expect(item(page, "Fictional report 62")).toHaveCount(1);
    service.holdRead = null;
    release();
    await expect(listed).toContainText("1 new");

    // A hidden tab marks nothing. The second session reads the message.
    const visibility = (state: string): Promise<void> =>
      page.evaluate((value) => {
        Object.defineProperty(document, "visibilityState", {
          value,
          configurable: true,
        });
        document.dispatchEvent(new Event("visibilitychange"));
      }, state);
    await visibility("hidden");
    await button(page, "Go to newest").click();
    await expect(item(page, "Fictional report 62")).toBeInViewport();
    const reads = (): unknown[] =>
      service.writes
        .filter((write) => write.call === "read")
        .map((write) => write.body);
    expect(reads()).toEqual([{ sequence: 60 }, { sequence: 61 }]);
    await visibility("visible");
    await expect
      .poll(reads)
      .toEqual([{ sequence: 60 }, { sequence: 61 }, { sequence: 62 }]);
    const own = page.getByRole("link", { name: /Fictional trail/ });
    await expect(own).toBeVisible();
    await expect(own).not.toContainText(" new");
    await listed.click();
    await expect(item(second, "Fictional report 62")).toBeInViewport();
    await expect(second.locator(".messages-new")).toHaveCount(0);
    expect(reads()).toHaveLength(3);
  } finally {
    await other.close();
  }
});

test("keeps the place of a reader when messages arrive", async ({
  page,
  request,
}) => {
  const service = new MessageService();
  service.update(CHANNEL, { unread: 0, read_sequence: 60 });
  const announce = await announcer(request);
  await openConversation(page, service);
  await history(page).focus();
  await page.keyboard.press("Home");
  const oldest = item(page, "Fictional report 11");
  await expect
    .poll(() => history(page).evaluate((region) => region.scrollTop))
    .toBe(0);
  const place = await oldest.boundingBox();
  for (const sequence of [61, 62]) {
    service.receive(CHANNEL);
    await announce();
    await expect(item(page, `Fictional report ${sequence}`)).toHaveCount(1);
    await expect(item(page, "Fictional report 10")).toHaveCount(0);
    expect(await oldest.boundingBox()).toEqual(place);
  }
  await button(page, "Earlier messages").click();
  await expect(page.locator(".message")).toHaveCount(62);
});

test("follows new messages near the end, and the page stays while a person types", async ({
  page,
  request,
}) => {
  const service = new MessageService();
  service.update(CHANNEL, { unread: 0, read_sequence: 60 });
  const announce = await announcer(request);
  await openConversation(page, service);
  // A person who moved up by less than one message still follows.
  await history(page).evaluate((region) => {
    region.scrollTop -= 60;
  });
  for (const sequence of [61, 62]) {
    service.receive(CHANNEL);
    await announce();
    await expect(item(page, `Fictional report ${sequence}`)).toBeInViewport();
  }
  const panel = page.locator(".app-panel-content");
  const lowerEdge = async (): Promise<number> => {
    const box = await composer(page).boundingBox();
    return Math.round((box?.y ?? 0) + (box?.height ?? 0));
  };
  await composer(page).click();
  const edge = await lowerEdge();
  for (const line of ["one", "two", "three", "four"]) {
    await composer(page).pressSequentially(line);
    await composer(page).press("Shift+Enter");
    await expect.poll(lowerEdge).toBe(edge);
    await expect(item(page, "Fictional report 62")).toBeInViewport();
  }
  expect(await panel.evaluate((element) => element.scrollTop)).toBe(0);
});

test("joins an earlier page only to the list that asked for it", async ({
  page,
  request,
}) => {
  const service = new MessageService();
  service.update(CHANNEL, { unread: 0, read_sequence: 60 });
  const announce = await announcer(request);
  await openConversation(page, service);
  await history(page).focus();
  await page.keyboard.press("Home");
  const { held, release } = gate();
  service.holdEarlier = held;
  await button(page, "Earlier messages").click();
  await expect.poll(() => service.earlierReads).toBe(1);
  await button(page, "Go to newest").click();
  // While the answer waits, a message arrives and another one loses its text.
  service.receive(CHANNEL);
  service.erase(CHANNEL, "message-5");
  await announce();
  await expect(item(page, "Fictional report 61")).toBeInViewport();
  const shown = await page.evaluateHandle(() => {
    const texts = new Set<string>();
    const read = (): void => {
      for (const text of document.querySelectorAll(".message-text"))
        texts.add(text.textContent ?? "");
    };
    new MutationObserver(read).observe(document.body, {
      childList: true,
      subtree: true,
    });
    return texts;
  });
  service.holdEarlier = null;
  release();
  await expect(page.locator(".message")).toHaveCount(61);
  await expect(history(page)).toContainText("Text deleted");
  expect(await shown.evaluate((texts) => [...texts])).not.toContain(
    "Fictional report 5",
  );
});

test("removes deleted text from every page on the screen", async ({ page }) => {
  await stopLiveUpdates(page);
  const service = new MessageService();
  // The newest page has no text, so only the earlier one can show the deletion.
  service.messages[CHANNEL] = Array.from({ length: 60 }, (_, index) =>
    message(
      index + 1,
      index < 10 ? {} : { text: null, text_state: "not_stored" },
    ),
  );
  await openConversation(page, service);
  const earlier = async (): Promise<void> => {
    await history(page).focus();
    await page.keyboard.press("Home");
    await press(button(page, "Earlier messages"));
    await expect(item(page, "Fictional report 9")).toHaveCount(1);
  };
  await earlier();
  await expectFocus(page, history(page));

  // Another administrator deletes one message, and any change makes this page read.
  service.erase(CHANNEL, "message-9");
  await refreshObservations(page);
  await expect(item(page, "Fictional report 9")).toHaveCount(0);
  await expect(item(page, "Fictional report 8")).toHaveCount(1);

  await openPlace(page, "Messages");
  await openSection(page, "Direct messages and deletion");
  await button(page, "Delete all messages").click();
  const { held, release } = gate();
  await page.route("**/api/v1/conversations/*/messages*", async (route) => {
    await held;
    await route.fallback();
  });
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete all messages" })
    .click();
  await expect(page.getByText("All messages were deleted.")).toBeVisible();
  // The conversation keeps no text from before, while its next read waits.
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(page.locator("h1#page-heading")).toHaveText("Fictional trail");
  await expect(page.locator("main")).not.toContainText("Fictional report");
  release();
  await expect(history(page)).toContainText("Text not saved");
  await expect(history(page)).not.toContainText("Fictional report");
});

test("says that a channel also goes out over MQTT", async ({ page }) => {
  const service = new MessageService();
  const readers = page.locator(".messages-readers");
  await openConversation(page, service);
  await expect(readers).toContainText("Anyone on this channel can read this.");
  const [sender] = service.senders.senders;
  if (!sender) throw new Error("The mock needs a radio.");
  service.senders.senders = [{ ...sender, over_mqtt: true }];
  await page.reload();
  await expect(readers).toContainText(
    "Anyone on this channel can read this, by radio and over MQTT.",
  );
});

test("explains why a message cannot leave", async ({ page }) => {
  const service = new MessageService();
  const [sender] = service.senders.senders;
  if (!sender) throw new Error("The mock needs a radio.");
  service.senders.senders = [
    { ...sender, ready: false, reason: "direct_key_unknown" },
  ];
  await openConversation(page, service, DIRECT);
  await composer(page).fill("Hello");
  await expect(page.locator(".messages-blocked")).toContainText(
    "BunnyUI does not have the public key of this radio yet",
  );
  await expect(button(page, "Send")).toBeDisabled();
  await expect(page.getByRole("button", { name: /^Reply to/ })).toHaveCount(0);

  service.senders.senders = [sender];
  await page.reload();
  // A letter with an accent takes two of the 200, and nothing goes in past them.
  await composer(page).fill("é".repeat(101));
  await expect(composer(page)).toHaveValue("é".repeat(100));
  await expect(composer(page)).toHaveAccessibleDescription(
    /Message is full\. Emoji and accented letters use more bytes than plain letters\./,
  );
  await expect(button(page, "Send")).toBeEnabled();
  service.nextSend = (route) =>
    problem(
      route,
      409,
      "no_verified_radio_session",
      "The radio is not connected.",
    );
  await button(page, "Send").click();
  await expect(page.locator(".messages-composer [role='alert']")).toContainText(
    "The radio is not connected.",
  );
  await expect(composer(page)).toHaveValue("é".repeat(100));
});

test("turns on sending where the person writes", async ({ page }) => {
  const service = new MessageService();
  service.senders.paused = true;
  const pause = new SendingPause();
  await pause.install(page);
  await openConversation(page, service);
  await composer(page).fill("Fictional report");
  const main = page.locator("#main");
  await expect(main).toContainText("All sending is paused");
  await expect(button(page, "Send")).toBeDisabled();
  await capture(page, "sending-paused");

  // A failure stays in the dialog, and another attempt works.
  pause.next = (route) =>
    problem(route, 409, "revision_conflict", "Somebody else changed it.");
  await turnOnSending(page);
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("status")).not.toBeEmpty();
  await expectAccessible(page);
  service.senders.paused = false;
  await dialog.getByRole("button", { name: "Turn on sending" }).click();
  await expect(main).not.toContainText("All sending is paused");
  await expect(composer(page)).toBeFocused();
  await expect(composer(page)).toHaveValue("Fictional report");
  await expect(button(page, "Send")).toBeEnabled();
  expect(pause.writes).toEqual([
    { epoch: EPOCH, revision: 3, paused: false },
    { epoch: EPOCH, revision: 3, paused: false },
  ]);
  expect(service.writes.filter(({ call }) => call !== "read")).toEqual([]);
});

test("asks an administrator when a person cannot turn on sending", async ({
  page,
}) => {
  const service = new MessageService();
  service.senders.paused = true;
  await withPermissions(page, [
    "observe:read",
    "messages:read",
    "messages:send",
    "radio:command",
  ]);
  await openConversation(page, service);
  await expect(page.locator("#main")).toContainText(
    "An administrator can turn it on.",
  );
  await expect(button(page, "Turn on sending")).toHaveCount(0);
});

test("names every state of a sent message and of a missing text", async ({
  page,
}) => {
  const service = new MessageService();
  const states: Record<DeliveryState, string> = {
    waiting: "Waiting to be sent",
    dispatched: "Handed to radio",
    sent: "Sent",
    delivered: "Delivered",
    no_confirmation: "It may still have arrived",
    refused: "This radio is not connected",
    unknown: "BunnyUI does not send it again",
    expired: "No radio could send this message within 10 minutes",
    canceled: "Canceled",
  };
  service.messages[DIRECT] = [
    ...Object.keys(states).map((state, index) =>
      message(index + 1, {
        sender: radio,
        outgoing: true,
        origin: index ? "web" : "app",
        receptions: [],
        delivery: delivery({
          command_id: `command-${index}`,
          state: state as DeliveryState,
          reason: state === "refused" ? "no_verified_radio_session" : null,
          changed_at: "2026-12-24T12:30:00Z",
        }),
      }),
    ),
    message(10, { text: null, text_state: "expired" }),
    message(11, { conflicting: true }),
    message(12, { text: "<b>bold</b>\nsecond line" }),
  ];
  service.messages[CHANNEL] = [
    message(1, {
      origin: "decoding",
      decoding: {
        at: "2026-12-24T13:00:00Z",
        channel_id: "channel-key",
        job_id: "job-1",
        key_revision: 2,
      },
    }),
  ];
  service.list.conversations = service.list.conversations.map((entry) => ({
    ...entry,
    unread: 0,
  }));
  // The whole conversation fits, so the capture shows every state.
  await page.setViewportSize({ width: 1440, height: 3200 });
  await openConversation(page, service, DIRECT);
  for (const [index, text] of Object.values(states).entries()) {
    const sent = item(page, `Fictional report ${index + 1}`);
    await expect(sent).toContainText(text);
    await expect(sent).toBeInViewport({ ratio: 1 });
  }
  // A radio that has the message gave it a number, so it can be answered.
  await expect(
    item(page, "Fictional report 2").getByRole("button", { name: "Reply" }),
  ).toHaveCount(1);
  await expect(
    item(page, "Fictional report 1").getByRole("button", { name: "Reply" }),
  ).toHaveCount(0);
  await expect(history(page)).toContainText("Text expired");
  await expect(item(page, "Fictional report 11")).toContainText(
    "This is the first one that arrived",
  );
  await expect(history(page).locator(".message-text").last()).toHaveText(
    "<b>bold</b>\nsecond line",
  );
  await capture(page, "states-1440");
  await expectAccessible(page);

  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("link", { name: /Fictional trail/ }).click();
  const decoded = item(page, "Fictional report 1");
  await expect(decoded).toContainText("Decoded later");
  await decoded.hover();
  await decoded.getByRole("button", { name: "Details", exact: true }).click();
  await expect(decoded).toContainText("with version 2 of the channel password");
  await capture(page, "decoded-1440");
  await expectAccessible(page);
});

test("stores and deletes text only after an administrator decides", async ({
  page,
}) => {
  const service = new MessageService();
  const [channel, direct] = service.list.conversations;
  if (!channel || !direct) throw new Error("The mock needs conversations.");
  service.list.conversations = [{ ...channel, stores_text: false }, direct];
  await openConversation(page, service);
  await expect(page.locator("main")).toContainText(
    "New messages appear without their text",
  );
  await openAdvanced(page);
  await button(page, "Save messages").click();
  const store = page.getByRole("dialog", {
    name: "Save the messages of this channel?",
  });
  await expect(store).toContainText(
    "Everyone who can read messages here sees it.",
  );
  await capture(page, "store-1440", false);
  await expectAccessible(page);
  await store.getByRole("button", { name: "Cancel" }).click();
  expect(service.writes.some((write) => write.call === "storage")).toBe(false);
  // The answer is lost, so the second attempt is the same request.
  service.nextStorage = (route) => route.abort("connectionreset");
  await button(page, "Save messages").click();
  await store.getByRole("button", { name: "Save messages" }).click();
  await expect(store.locator(".field-error")).toHaveText(/\S/);
  await store.getByRole("button", { name: "Save messages" }).click();
  await expect(store).toBeHidden();
  const [first, repeated] = service.writes.filter(
    (write) => write.call === "storage",
  );
  expect(repeated).toEqual(first);
  await press(button(page, "Stop saving messages"));
  await expectFocus(page, button(page, "Save messages"));

  const last = item(page, "Fictional report 60");
  await last.hover();
  await last.getByRole("button", { name: "Details", exact: true }).click();
  await last.getByRole("button", { name: "Delete message" }).click();
  const one = page.getByRole("dialog", { name: "Delete this message?" });
  await one.getByRole("button", { name: "Delete message text" }).click();
  await expect(one).toBeHidden();
  await expect(history(page)).toContainText("Text deleted");
  await expect(item(page, "Fictional report 59")).toHaveCount(1);

  await button(page, "Delete all messages here").click();
  const all = page.getByRole("dialog", { name: "Delete all messages here?" });
  await all.getByRole("button", { name: "Delete messages" }).click();
  await expect(all).toBeHidden();
  await expect(history(page)).not.toContainText("Fictional report");

  await openSection(page, "Direct messages and deletion");
  const policy = page.getByLabel("Save direct messages");
  await expect(policy).toBeChecked();
  await policy.click();
  await expect(policy).not.toBeChecked();
  await expect(
    page.getByText("New direct messages are listed without their text."),
  ).toBeVisible();
  await button(page, "Delete all messages").click();
  const every = page.getByRole("dialog", { name: "Delete all messages?" });
  await every.getByRole("button", { name: "Delete all messages" }).click();
  await expect(every).toBeHidden();
  const calls = service.writes.filter(
    (write) => write.call !== "read" && write !== repeated,
  );
  expect(calls.map((write) => write.call)).toEqual([
    "storage",
    "storage",
    "delete message",
    "delete conversation",
    "policy",
    "delete all",
  ]);
  expect(new Set(calls.map((write) => write.key)).size).toBe(calls.length);
});

test("decodes older packets on request and stops the job", async ({ page }) => {
  const service = new MessageService();
  await service.install(page);
  await page.goto("/messages");
  const settings = await openSection(page, "Decode older packets");
  await page.getByLabel("Packets received in").selectOption("The last 7 days");
  await button(page, "Decode packets").click();
  const jobs = page.getByRole("list", { name: "Decoding jobs" });
  await expect(jobs).toContainText("Running, 50% examined");
  await expect(jobs).toContainText("12 of 40 unreadable packets decoded");
  const body = service.writes[0]?.body as { since: string; until: string };
  expect(Date.parse(body.until) - Date.parse(body.since)).toBe(7 * 86_400_000);
  await capture(page, "decoding-1440");
  await expectAccessible(page);
  await press(page.getByRole("button", { name: /^Stop job/ }));
  await expect(jobs).toContainText("Stopped, 50% examined");
  await expect(settings.getByRole("status")).toHaveText(
    "Decoding for Fictional trail: Stopped.",
  );
  const resume = page.getByRole("button", { name: /^Continue job/ });
  await expectFocus(page, resume);
  await resume.press("Enter");
  await expect(jobs).toContainText("Running");
  const stop = page.getByRole("button", { name: /^Stop job/ });
  await expectFocus(page, stop);

  // A second job of the same channel has its own name.
  const [first] = service.jobs;
  if (!first) throw new Error("The mock needs a job.");
  service.jobs = [
    { ...job, id: "job-2", created_at: "2026-12-24T18:00:00Z" },
    first,
  ];
  await expect(stop).toHaveCount(2);
  const names = await stop.evaluateAll((items) =>
    items.map((element) => element.getAttribute("aria-label")),
  );
  expect(new Set(names).size).toBe(2);
  // The job ends by itself while its button has focus.
  service.jobs = [{ ...first, state: "finished", ended_at: first.until }];
  await expect(jobs).toContainText("Finished");
  await expectFocus(page, settings.getByRole("heading"));
});

test("opens a direct conversation with a node that never wrote", async ({
  page,
}) => {
  const service = new MessageService();
  await service.install(page);
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", { value: undefined });
  });
  await page.route("**/api/v1/snapshot", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: {
        ...(await response.json()),
        nodes: [
          {
            ...ridge,
            protocol: "meshtastic",
            network_id: "fictional-network",
            source_id: "fictional-radio",
          },
        ],
      },
    });
  });
  service.messages[DIRECT] = [];
  await page.goto("/messages");
  await page.getByText("Write to one radio", { exact: true }).click();
  await page.getByLabel("Radio", { exact: true }).fill("Nobody");
  await button(page, "Open conversation").click();
  await expect(page.getByLabel("Radio", { exact: true })).toBeFocused();
  await expect(page.getByText("Choose a radio from the list.")).toBeVisible();
  expect(service.writes).toEqual([]);
  if (!ridge.name) throw new Error("The mock needs a named node.");
  await page.getByLabel("Radio", { exact: true }).fill("Ridge");
  await page.getByRole("option", { name: ridge.name }).click();
  await button(page, "Open conversation").click();
  await expect(page).toHaveURL(`/messages/${DIRECT}`);
  await expect(history(page)).toContainText(
    "No messages in this conversation yet.",
  );
  expect(service.writes).toEqual([
    {
      call: "open",
      body: { source_id: "fictional-radio", node_id: ridge.id },
      key: undefined,
    },
  ]);
});

for (const [label, width, height] of [
  ["320", 320, 800],
  ["zoom-200", 720, 500],
] as const)
  test(`reflows the list and a conversation at ${label}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const service = new MessageService();
    await service.install(page);
    await page.goto("/messages");
    const channel = page.getByRole("link", { name: /Fictional trail/ });
    await expect(channel).toBeVisible();
    await capture(page, `list-${label}`);
    await expectAccessible(page);
    await channel.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("h1#page-heading")).toBeFocused();
    await expect(page.locator("h1#page-heading")).toHaveText("Fictional trail");
    await expect(
      page.getByRole("heading", { level: 2, name: "Message history" }),
    ).toHaveCount(1);
    await expect(composer(page)).toBeVisible();
    await capture(page, `conversation-${label}`);
    await expectAccessible(page);
    await expect(backLink(page)).toHaveText("Messages");
    await backLink(page).click();
    await expect(page.locator("#page-heading")).toHaveText("Messages");
  });

test("shows only what an account may do", async ({ page }) => {
  const service = new MessageService();
  await withPermissions(page, ["observe:read", "messages:read"]);
  await openConversation(page, service);
  await expect(composer(page)).toBeDisabled();
  await expect(page.locator(".messages-blocked")).toContainText(
    "Your account cannot send messages.",
  );
  await expect(page.getByText(/^Advanced/)).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: /Fictional trail/ }),
  ).toBeVisible();
  for (const section of [
    "Write to one radio",
    "Advanced: stored messages and older packets",
  ])
    await expect(page.getByText(section, { exact: true })).toHaveCount(0);
});

test("reads no messages without the permission", async ({ page }) => {
  let reads = 0;
  await page.route("**/api/v1/conversations**", (route) => {
    reads += 1;
    return route.fallback();
  });
  await withPermissions(page, ["observe:read"]);
  await page.goto(`/messages/${CHANNEL}`);
  await expect(page.locator("main")).toContainText(
    "This page needs an account that can read messages.",
  );
  expect(reads).toBe(0);
});

test("keeps its settings and a decoding job in the real service", async ({
  page,
}) => {
  test.setTimeout(100_000);
  await page.goto("/messages");
  const channel = page.getByRole("link", { name: new RegExp(name) });
  // A worker lists the channels of new keys once a minute, without any message.
  await expect(channel).toBeVisible({ timeout: 75_000 });
  await expect(channel).toContainText("No messages yet");
  await channel.click();
  const notice = page.getByText("New messages appear without their text");
  await expect(history(page)).toContainText("No messages in this conversation");
  await expect(notice).toHaveCount(0);
  await expect(page.locator(".messages-blocked")).toContainText(
    "Sending is paused in BunnyUI.",
  );
  // A new channel saves its messages until an administrator stops that.
  await openAdvanced(page);
  await button(page, "Stop saving messages").click();
  await expect(notice).toBeVisible();
  await button(page, "Save messages").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Save messages" })
    .click();
  await expect(button(page, "Stop saving messages")).toBeVisible();
  await expect(notice).toHaveCount(0);
  await page.reload();
  await openAdvanced(page);
  await button(page, "Delete all messages here").click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Delete messages" }).click();
  await expect(dialog).toBeHidden();

  await expect(channel).toBeVisible();
  await openSection(page, "Direct messages and deletion");
  // The name of the group is there only beside those of other tests.
  const policies = page.getByRole("checkbox", {
    name: /^Save direct messages/,
  });
  await expect(policies.first()).toBeVisible();
  const policy =
    (await policies.count()) > 1
      ? policies.and(page.getByRole("checkbox", { name: `of ${name} network` }))
      : policies;
  await expect(policy).toBeChecked();
  await policy.click();
  await expect(policy).not.toBeChecked();
  await openSection(page, "Decode older packets");
  await page
    .getByLabel("Channel", { exact: true })
    .selectOption({ label: `${name} (${name} network)` });
  await button(page, "Decode packets").click();
  const job = page
    .getByRole("list", { name: "Decoding jobs" })
    .getByRole("listitem")
    .filter({ hasText: name });
  // The replay fixture has no connector that could open the key and finish the job.
  await expect(job).toContainText("Running, 0% examined");
  await job.getByRole("button", { name: "Stop job" }).click();
  await expect(job).toContainText("Stopped");
});

test("reads without send permission and finds radios again when permission returns", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new MessageService();
  const permissions = ["observe:read", "messages:read", "messages:send"];
  await withPermissions(page, permissions);
  await service.install(page);
  await page.route(
    "**/api/v1/conversations/*/senders",
    (route) => {
      permissions.pop();
      return problem(
        route,
        403,
        "permission_denied",
        "Sending is no longer allowed.",
      );
    },
    { times: 1 },
  );
  await page.goto(`/messages/${DIRECT}`);
  await expect(history(page)).toContainText("Fictional report 1");
  await expect(page.locator(".messages-blocked")).toContainText(
    "Your account cannot send messages.",
  );
  permissions.push("messages:send");
  await refreshObservations(page);
  await expect(button(page, "Send")).toBeEnabled();
  await composer(page).fill("A short walk.");
  await button(page, "Send").click();
  await button(page, "Cancel").click();
  await expect(history(page)).toContainText("Canceled");
});

test("revoking read permission cancels a pending conversation list", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new MessageService();
  const permissions = ["observe:read", "messages:read"];
  await withPermissions(page, permissions);
  await service.install(page);
  await page.goto("/messages");
  await expect(
    page.getByRole("link", { name: /Fictional trail/ }),
  ).toBeVisible();
  const { held, release } = gate();
  await page.route("**/api/v1/conversations", async (route) => {
    await held;
    await route.fulfill({ json: service.list });
  });
  const canceled = page.waitForEvent("requestfailed", (request) =>
    request.url().endsWith("/conversations"),
  );
  permissions.pop();
  try {
    await refreshObservations(page);
    await expect(page.locator("main")).toContainText(
      "This page needs an account that can read messages.",
    );
    await canceled;
  } finally {
    release();
  }
  await expect(page.getByRole("link", { name: /Fictional trail/ })).toHaveCount(
    0,
  );
  // Only a new check can bring the page back.
  permissions.push("messages:read");
  await button(page, "Check access again").click();
  await expect(
    page.getByRole("link", { name: /Fictional trail/ }),
  ).toBeVisible();
});

test("revoking read permission removes an open conversation", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new MessageService();
  const permissions = ["observe:read", "messages:read"];
  await withPermissions(page, permissions);
  await openConversation(page, service);
  await expect(history(page)).toContainText("Fictional report 1");
  permissions.pop();
  await refreshObservations(page);
  await expect(page.locator("main")).toContainText(
    "This page needs an account that can read messages.",
  );
  await expect(history(page)).toHaveCount(0);
  await expect(page.locator("main")).not.toContainText("Fictional report 1");
});

test("keeps what a person typed for a new message while a conversation or the map is used", async ({
  page,
}) => {
  const service = new MessageService();
  await service.install(page);
  // One radio alone stands in the middle of the clear part of the map.
  await page.route("**/api/v1/workspace*", async (route) => {
    const response = await route.fetch();
    const payload = (await response.json()) as Workspace;
    const nodes = payload.nodes.filter((node) => node.position).slice(0, 1);
    await route.fulfill({
      response,
      json: { ...payload, nodes, links: [], traffic: [] },
    });
  });
  const surface = page.getByTestId("renderer-surface");
  const press = async () =>
    page
      .locator(".renderer-canvas")
      .click({ position: await clearCenter(page) });
  // This press opens a radio while the map is the place that is open.
  await page.goto("/map");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await press();
  await expect(selectionPanel(page)).toBeVisible();

  await page.goto("/messages");
  await expect(surface).toHaveAttribute("data-ready", "true");
  await page.getByText("Write to one radio", { exact: true }).click();
  const to = page.getByLabel("Radio", { exact: true });
  await to.fill("Fictional and not chosen yet");
  await press();
  await expect(selectionPanel(page)).toBeVisible();
  await openPlace(page, "Messages");
  await expect(to).toHaveValue("Fictional and not chosen yet");

  await page.getByRole("link", { name: /Fictional trail/ }).click();
  await expect(history(page)).toBeVisible();
  await expect(to).toHaveValue("Fictional and not chosen yet");
});

test("reads the list again after a deletion, because it shows the newest text", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  await openConversation(page, new MessageService(), DIRECT);
  const first = item(page, "Fictional report 1");
  await first.hover();
  await first.getByRole("button", { name: "Details", exact: true }).click();
  await button(page, "Delete message").click();
  const list = page.waitForRequest(
    (request) =>
      request.method() === "GET" && /\/conversations$/.test(request.url()),
  );
  await button(page, "Delete message text").click();
  await list;
  await expect(history(page)).toContainText("Text deleted");
});

test("closes a pending deletion when the service revokes administration", async ({
  page,
}) => {
  const service = new MessageService();
  const permissions = ["observe:read", "messages:read", "admin"];
  await withPermissions(page, permissions);
  await openConversation(page, service, DIRECT);
  const first = item(page, "Fictional report 1");
  await first.hover();
  await first.getByRole("button", { name: "Details", exact: true }).click();
  await button(page, "Delete message").click();
  permissions.pop();
  await page.route("**/api/v1/messages/*/text", (route) =>
    problem(route, 403, "permission_denied", "Administration is required."),
  );
  await button(page, "Delete message text").click();
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(button(page, "Delete message")).toHaveCount(0);
  await expect(history(page)).toContainText("Fictional report 1");
});

test("protects the pending reply and keeps later edits after returning", async ({
  page,
}) => {
  await stopLiveUpdates(page);
  const service = new MessageService();
  await openConversation(page, service, DIRECT);
  const { held, release } = gate();
  service.nextSend = async (route) => {
    await held;
    await service.accept(route);
  };
  const first = item(page, "Fictional report 1");
  await first.hover();
  const reply = first.getByRole("button", { name: "Reply", exact: true });
  await reply.click();
  await composer(page).fill("The first draft");
  await button(page, "Send reply").click();
  try {
    await expect(reply).toBeDisabled();
    await expect(button(page, "Remove reply")).toBeDisabled();
    await page.getByRole("link", { name: /Fictional trail/ }).click();
    await expect(composer(page)).toHaveValue("");
    await page.getByRole("link", { name: /Fictional Ridge/ }).click();
    await expect(composer(page)).toHaveValue("The first draft");
    await composer(page).fill("The replacement draft");
  } finally {
    release();
  }
  await refreshObservations(page);
  await expect(history(page)).toContainText("The first draft");
  await expect(composer(page)).toHaveValue("The replacement draft");
});

test("keeps reception evidence and deletes just one grouped tapback", async ({
  page,
}) => {
  const service = new MessageService();
  service.messages[DIRECT] = [
    message(1),
    message(2, {
      text: "👍",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      conflicting: true,
    }),
    message(3, {
      text: "❤️",
      tapback: true,
      answers_packet: true,
      reply_to: "message-1",
      sender: valley,
    }),
  ];
  await openConversation(page, service, DIRECT);
  const thumbsPill = page.getByRole("button", { name: "👍, 1 reaction" });
  const heartPill = page.getByRole("button", { name: "❤️, 1 reaction" });
  await expect(thumbsPill).toBeVisible();
  await expect(heartPill).toBeVisible();
  await thumbsPill.click();
  const who = page.getByRole("region", { name: "👍 Who reacted" });
  await expect(who).toContainText("different text");
  await expect(who.getByText(/SNR 5\.5 dB/)).toBeVisible();
  await who.getByRole("button", { name: "Delete reaction" }).click();
  await button(page, "Delete message text").click();
  await expect(thumbsPill).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Text deleted, 1 reaction" }),
  ).toBeVisible();
  await expect(heartPill).toBeVisible();
  await expect(history(page)).toContainText("Fictional report 1");
});

test("closes storage dialogs without leaving their errors on the page", async ({
  page,
}) => {
  const service = new MessageService();
  await openConversation(page, service);
  for (const [section, buttonName, confirm, path, back] of [
    [
      "Advanced: saving and deleting messages",
      "Delete all messages here",
      "Delete messages",
      "conversations/*/text",
      true,
    ],
    [
      "Direct messages and deletion",
      "Delete all messages",
      "Delete all messages",
      "message-text",
      false,
    ],
  ] as const) {
    await page.route(`**/api/v1/${path}`, (route) =>
      problem(route, 503, "storage_unavailable", "Deletion failed."),
    );
    if (back) await openAdvanced(page);
    else await openSection(page, section);
    await button(page, buttonName).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: confirm, exact: true }).click();
    await expect(dialog).toContainText("Deletion failed.");
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(page.locator("main")).not.toContainText("Deletion failed.");
  }
});

test("reuses the request key and exact body after a lost storage or decoding response", async ({
  page,
}) => {
  const service = new MessageService();
  await service.install(page);
  await page.goto("/messages");
  for (const [section, path, action] of [
    [
      "Direct messages and deletion",
      "message-policies/*",
      page.getByLabel("Save direct messages"),
    ],
    ["Decode older packets", "decoding-jobs", button(page, "Decode packets")],
  ] as const) {
    const attempts: Array<{ key: string | undefined; body: string | null }> =
      [];
    await page.route(`**/api/v1/${path}`, (route) => {
      const request = route.request();
      if (request.method() === "GET") return route.fallback();
      attempts.push({
        key: request.headers()["idempotency-key"],
        body: request.postData(),
      });
      return attempts.length === 1
        ? route.abort("connectionreset")
        : route.fallback();
    });
    const error = (await openSection(page, section)).locator(".field-error");
    await action.click();
    await expect(error).toHaveText(/\S/);
    await action.click();
    await expect(error).toBeEmpty();
    expect(attempts).toHaveLength(2);
    expect(attempts[0]?.key).toBeTruthy();
    expect(attempts[1]).toEqual(attempts[0]);
  }
});

test("recovers from a failed decoding read and drops a stale poll before stopping", async ({
  page,
}) => {
  const service = new MessageService();
  service.jobs = [job];
  await service.install(page);
  await page.route(
    "**/api/v1/decoding-jobs",
    (route) => problem(route, 503, "storage_unavailable", "Cannot list jobs."),
    { times: 1 },
  );
  await page.goto("/messages");
  await openSection(page, "Decode older packets");
  await button(page, "Reload decoding jobs").click();
  const jobs = page.getByRole("list", { name: "Decoding jobs" });
  await expect(jobs).toContainText("Running");
  const { held, release } = gate();
  const canceled = page.waitForEvent("requestfailed", (request) =>
    request.url().endsWith("/decoding-jobs"),
  );
  const poll = page.waitForRequest("**/api/v1/decoding-jobs");
  await page.route(
    "**/api/v1/decoding-jobs",
    async (route) => {
      await held;
      await route.fulfill({ json: { jobs: [job] } });
    },
    { times: 1 },
  );
  try {
    await poll;
    await page.getByRole("button", { name: /^Stop job/ }).click();
    await expect(jobs).toContainText("Stopped");
    await canceled;
  } finally {
    release();
  }
  await expect(
    page.getByRole("button", { name: /^Continue job/ }),
  ).toBeVisible();
});

test("refreshes the conversations as each job finishes", async ({ page }) => {
  const service = new MessageService();
  const first = { ...job, id: "job-2" };
  service.jobs = [first, job];
  await service.install(page);
  await page.goto("/messages");
  const listed = page.getByRole("link", { name: /Fictional Ridge/ });
  await expect(listed).not.toContainText(" new");
  await openSection(page, "Decode older packets");
  const stop = page.getByRole("button", { name: /^Stop job/ });
  await expect(stop).toHaveCount(2);
  service.receive(DIRECT);
  service.jobs = [{ ...first, state: "finished", ended_at: first.until }, job];
  await expect(stop).toHaveCount(1);
  await expect(listed).toContainText("2 new");
  await listed.click();
  await expect(history(page)).toContainText("Fictional report 2");
});

test("gives the empty list a section heading", async ({ page }) => {
  const service = new MessageService();
  service.list.conversations = [];
  await service.install(page);
  await page.goto("/messages");
  await expect(
    page.getByRole("heading", { level: 2, name: "No conversations yet" }),
  ).toBeVisible();
});

test("keeps the confirmed read position when the first list arrives late", async ({
  page,
}) => {
  const service = new MessageService();
  await service.install(page);
  const { held, release } = gate();
  const initial = service.list;
  await page.route("**/api/v1/conversations", async (route) => {
    await held;
    await route.fulfill({ json: initial });
  });
  const read = page.waitForResponse("**/api/v1/conversations/*/read");
  try {
    await page.goto(`/messages/${CHANNEL}`);
    await (await read).finished();
    await expect(history(page)).toContainText("Fictional report 60");
  } finally {
    release();
  }
  const link = page.getByRole("link", { name: /Fictional trail/ });
  await expect(link).toBeVisible();
  await expect(link).not.toContainText(" new");
});
