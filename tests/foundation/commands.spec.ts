import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Command,
  CommandEvidence,
  CommandSubmitInput,
  Identity,
  NodeCommandCapabilities,
  RouteReport,
} from "../../contracts/foundation-client/types.gen";
import {
  EPOCH,
  mockCommands as mock,
  NODE,
  options,
  recorded,
  SendingPause,
} from "./commands-mock";
import {
  allowReauthentication,
  compactInspector,
  fixtureMetadata,
  fixtureState,
  reauthenticate,
  signInFixture,
} from "./fixture-auth";
import { expectReflow } from "./page-checks";
import { radio, serve } from "./radio-mesh";
import {
  backLink,
  fact,
  moveTo,
  openInspector,
  openLegend,
  openRadioPage,
  radioRow,
  refreshExpiredSession,
  selectionHeading,
  selectionPanel,
} from "./workspace-controls";
import { makeLink } from "./workspace-data";

let authenticated: Awaited<ReturnType<APIRequestContext["storageState"]>>;
test.beforeAll(async ({ request }) => {
  authenticated = await signInFixture(request);
});
test.beforeEach(async ({ context, page }) => {
  await context.addCookies(authenticated.cookies);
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

const requestRows = (page: Page) => page.locator(".request-rows > li");

const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });

async function open(page: Page): Promise<void> {
  await page.goto("/nodes");
  await radioRow(page, /Fixture Ridge/).click();
  await openRadioPage(page, "Remote requests");
  await expect(
    page.getByRole("heading", { name: "Earlier requests", exact: true }),
  ).toBeVisible();
}

/** Two radios can send, so BunnyUI cannot choose one on its own. */
function twoSenders(): NodeCommandCapabilities {
  const known = options();
  const [first] = known.sources;
  if (!first) throw new Error("The synthetic options need a radio");
  return {
    ...known,
    sources: [
      first,
      {
        ...first,
        id: "fictional-radio-2",
        name: "Fictional second radio",
        physical_id: "!22222222",
      },
    ],
  };
}

const offerTwoSenders = (page: Page) =>
  page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: twoSenders() }),
  );

async function capture(page: Page, name: string): Promise<void> {
  const directory = resolve(fixtureState as string, "command-reference");
  mkdirSync(directory, { recursive: true });
  await page.screenshot({
    path: resolve(directory, name),
    fullPage: !name.includes("320"),
  });
}

test("asks which radio sends when there are two, and names it before anything is sent", async ({
  page,
}) => {
  const history: Command[] = [];
  await mock(page, { history });
  await offerTwoSenders(page);
  const writes: CommandSubmitInput[] = [];
  await page.route(/\/api\/v1\/commands$/, async (route) => {
    writes.push(route.request().postDataJSON() as CommandSubmitInput);
    history.push(recorded("queued"));
    await route.fulfill({ status: 202, json: recorded("queued") });
  });
  await open(page);
  const ask = button(page, "Ask");
  const sender = page.getByLabel("Send it with", { exact: true });
  await ask.click();
  await expect(sender).toBeFocused();
  await expect(sender).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(writes).toEqual([]);
  await sender.selectOption("fictional-radio");
  await ask.click();
  const dialog = page.getByRole("dialog", { name: "Send this request?" });
  await expect(dialog).toContainText("Fictional command radio (!87654321)");
  await expect(dialog).toContainText("Fixture Ridge (!12345678)");
  await expect(dialog).toContainText("on channel Fictional");
  await expect(dialog).toContainText("at most 3 hops");
  await page.keyboard.press("Escape");
  await expect(ask).toBeFocused();
  await expect(sender).not.toHaveAttribute("aria-invalid", "true");
  expect(writes).toEqual([]);
  await capture(page, "command-ready-1440.png");
  await ask.click();
  await button(page, "Send the request").click();
  await expect(selectionPanel(page)).toContainText("BunnyUI has your request");
  await expect(requestRows(page).first()).toContainText("Waiting to be sent.");
  expect(writes).toEqual([
    {
      node_id: NODE,
      source_id: "fictional-radio",
      operation: "traceroute",
      epoch: EPOCH,
      channel_index: 0,
      ttl_seconds: 300,
      response_timeout_seconds: 60,
    },
  ]);
});

test("sends with the only radio and its first channel without a question", async ({
  page,
}) => {
  await mock(page);
  await open(page);
  await expect(page.getByLabel("Send it with", { exact: true })).toHaveCount(0);
  await expect(selectionPanel(page)).toContainText(
    "Fictional command radio sends it.",
  );
  await button(page, "Ask").click();
  const dialog = page.getByRole("dialog", { name: "Send this request?" });
  await expect(dialog).toContainText("Fictional command radio (!87654321)");
  await expect(dialog).toContainText("on channel Fictional");
});

test("explains when the only ready radio has no usable channel", async ({
  page,
}) => {
  await mock(page);
  const capabilities = options();
  capabilities.sources = capabilities.sources.map((sender) => ({
    ...sender,
    channel_indices: [],
  }));
  await page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: capabilities }),
  );
  await open(page);
  await expect(selectionPanel(page)).toContainText(
    "Your radio has no channel that it can use for this.",
  );
  await expect(button(page, "Ask")).toBeDisabled();
});

test("remembers the last accepted channel for each sending radio", async ({
  page,
}) => {
  await mock(page);
  let capabilities = twoSenders();
  await page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: capabilities }),
  );
  const sent: CommandSubmitInput[] = [];
  await page.route(/\/api\/v1\/commands$/, (route) => {
    sent.push(route.request().postDataJSON() as CommandSubmitInput);
    return route.fulfill({ status: 202, json: recorded("queued") });
  });
  const sender = page.getByLabel("Send it with", { exact: true });
  const channel = page.getByLabel("Channel", { exact: true });
  await open(page);
  await sender.selectOption("fictional-radio");
  await channel.selectOption("1");
  await button(page, "Ask").click();
  await expect(page.getByRole("dialog")).toContainText("on channel Workshop");
  await button(page, "Send the request").click();
  await expect(selectionPanel(page)).toContainText("BunnyUI has your request");
  expect(sent.map((request) => request.channel_index)).toEqual([1]);

  await page.reload();
  await sender.selectOption("fictional-radio-2");
  await expect(channel).toHaveValue("0");
  await sender.selectOption("fictional-radio");
  await expect(channel).toHaveValue("1");
  await channel.selectOption("0");
  await button(page, "Ask").click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();

  await page.reload();
  await sender.selectOption("fictional-radio");
  await expect(channel).toHaveValue("1");
  capabilities = {
    ...capabilities,
    sources: capabilities.sources.map((option) => ({
      ...option,
      channel_names: { "0": "Fictional", "1": "Replaced channel" },
    })),
  };
  await page.reload();
  await sender.selectOption("fictional-radio");
  await expect(channel).toHaveValue("0");
  expect(sent).toHaveLength(1);
});

test("keeps an uncertain submission intact across a window change and newer server epoch", async ({
  page,
}) => {
  await mock(page);
  const writes: Array<{ body: CommandSubmitInput; key?: string }> = [];
  await page.route(/\/api\/v1\/commands$/, async (route) => {
    writes.push({
      body: route.request().postDataJSON() as CommandSubmitInput,
      key: route.request().headers()["idempotency-key"],
    });
    if (writes.length === 1) {
      await page.route("**/api/v1/nodes/*/commands/capabilities", (later) =>
        later.fulfill({
          json: { ...options(), epoch: "87654321-1234-4234-8234-123456789abc" },
        }),
      );
      await route.abort("failed");
    } else await route.fulfill({ status: 202, json: recorded("queued") });
  });
  await open(page);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const confirm = page.getByRole("button", {
    name: "Send the request",
    exact: true,
  });
  await confirm.click();
  await expect(page.getByRole("dialog")).toContainText(
    "The service could not be reached",
  );
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", {
      name: "Ask",
      exact: true,
    }),
  ).toBeDisabled();
  await page
    .getByRole("button", {
      name: "Finish the last change",
      exact: true,
    })
    .click();
  await compactInspector(page);
  await expect(
    page.getByRole("dialog", { name: "Send this request?" }),
  ).toBeVisible();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText("BunnyUI has your request");
  expect(writes).toHaveLength(2);
  expect(writes[0]?.key).toBeTruthy();
  expect(writes[1]).toEqual(writes[0]);
});

test("explains unknown outcomes and preserves observer access in a compact enlarged-text view", async ({
  page,
}) => {
  await mock(page, { history: [recorded()] });
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: ["observe:read"] },
    });
  });
  await open(page);
  const unknown =
    "It may or may not have been sent. BunnyUI does not send it again";
  await expect(requestRows(page)).toContainText(unknown);
  await openInspector(page);
  await expect(selectionPanel(page)).toContainText(
    "Your account cannot send requests.",
  );
  await expect(button(page, "Ask")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /^(Pause all|Turn on) sending$/ }),
  ).toHaveCount(0);
  await compactInspector(page);
  await expect(requestRows(page)).toContainText(unknown);
  await expect(
    selectionPanel(page).locator("details.advanced"),
  ).toHaveAttribute("open", "");
  await capture(page, "command-observer-320.png");
  await page.addStyleTag({ content: "html { font-size: 200% !important; }" });
  await expectReflow(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(
    accessibility.violations.map((item) => ({
      id: item.id,
      targets: item.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
});

test("warns that turning on sending can send all eligible queued requests", async ({
  page,
}) => {
  await mock(page, { paused: true });
  const pause = new SendingPause();
  await pause.install(page);
  await open(page);
  await expect(selectionPanel(page)).toContainText("All sending is paused");
  await openInspector(page);
  await expect(button(page, "Ask")).toBeDisabled();
  await button(page, "Turn on sending").click();
  await expect(page.getByRole("dialog")).toContainText(
    "also from other people",
  );
  expect(pause.writes).toEqual([]);
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Turn on sending" })
    .click();
  await expect(button(page, "Pause all sending")).toBeVisible();
  await expect(button(page, "Ask")).toBeEnabled();
  expect(pause.writes).toEqual([{ epoch: EPOCH, revision: 3, paused: false }]);
});

test("shows directional traceroute hops, signal, and authenticity without equating correlation with identity", async ({
  page,
}) => {
  const result = recorded("completed");
  result.evidence = [
    {
      kind: "reply",
      source_id: "fictional-radio",
      generation: 2,
      network_id: "fictional-network",
      request_packet_id: 987,
      origin_id: "!12345678",
      destination_id: "!87654321",
      observed_at: "2026-12-24T12:00:01Z",
      ingest_class: "live",
      packet_type: "traceroute",
      payload_decoded: true,
      authenticity: "channel_encrypted",
      via_mqtt: false,
      traceroute: {
        forward: [0x11111111],
        reverse: [0x22222222],
        forward_snr_db: [7.25, null],
        reverse_snr_db: [-2.5],
        request_id: 987,
      },
    },
  ];
  await mock(page, { history: [result] });
  await open(page);
  const [row] = await requestRows(page).all();
  if (!row) throw new Error("The request must be listed");
  await expect(row).toContainText("Answered.");
  await expect(row).toContainText("There: !11111111");
  await expect(row).toContainText("!11111111 to !12345678: signal unknown");
  await expect(row).toContainText("Back: !22222222");
  const advanced = await openInspector(page);
  await expect(fact(advanced, "Hops there")).toHaveText("!11111111");
  await expect(fact(advanced, "Hops back")).toHaveText("!22222222");
  await expect(fact(advanced, "SNR there")).toHaveText("7.25 dB, unknown");
  await expect(fact(advanced, "SNR back")).toHaveText("-2.5 dB");
  await expect(advanced).toContainText(
    "That alone does not prove who sent the answer.",
  );
});

function neighborReply(): Command {
  const result = recorded("completed");
  result.request.operation = "request_neighbor_info";
  result.evidence = [
    {
      kind: "reply",
      source_id: "fictional-radio",
      generation: 2,
      network_id: "fictional-network",
      request_packet_id: 987,
      origin_id: "!12345678",
      destination_id: "!87654321",
      observed_at: "2026-12-24T11:58:00Z",
      ingest_class: "live",
      packet_type: "neighborinfo",
      payload_decoded: true,
      authenticity: "channel_encrypted",
      via_mqtt: false,
      answer: {
        neighbors: [
          { native_id: 0x22222222, snr_db: -16.5 },
          { native_id: 0x11111111, snr_db: 9 },
        ],
      },
    },
  ];
  return result;
}

test("compares two saved traces and can load an older reply without sending", async ({
  page,
}) => {
  const current = recorded("completed");
  const earlier = recorded("completed");
  earlier.request.id = "fictional-command-2";
  earlier.changed_at = "2026-12-23T12:00:01Z";
  const evidence = neighborReply().evidence?.[0];
  if (!evidence) throw new Error("A fictional reply is required");
  current.evidence = [
    {
      ...evidence,
      traceroute: {
        forward: [],
        forward_snr_db: [-6],
        reverse: [],
        reverse_snr_db: [null],
        reverse_mqtt: [true],
      },
    },
  ];
  earlier.evidence = [
    {
      ...evidence,
      observed_at: earlier.changed_at,
      traceroute: {
        forward: [0x11111111],
        forward_snr_db: [7, -17],
        reverse: [],
      },
    },
  ];
  await mock(page);
  let writes = 0;
  await page.route(/\/api\/v1\/commands(?:\?.*)?$/, (route) => {
    if (route.request().method() === "POST") writes++;
    const after = new URL(route.request().url()).searchParams.has("after");
    return route.fulfill({
      json: {
        commands: after ? [earlier] : [current],
        next_after: after ? null : "older",
      },
    });
  });
  await page.goto(
    `/map?selected_kind=node&selected=${NODE}&selected_page=routes`,
  );
  const panel = selectionPanel(page);
  await expect(panel).toContainText("Back: Over MQTT");
  await panel.getByRole("button", { name: "Load older traces" }).click();
  await expect(panel).toContainText("There: !11111111");
  await expect(panel).toContainText("signal -17 dB, weak");
  await expect(panel).toContainText("Back: unknown");
  await capture(page, "compare-traces.png");
  expect(writes).toBe(0);
});

test("lists the radios that another radio hears, with their signals", async ({
  page,
}) => {
  const result = neighborReply();
  await mock(page, { history: [result] });
  await open(page);
  await expect(requestRows(page)).toHaveText(
    /The radios that it hears.*Answered\..*It hears 2 radios:.*!11111111: signal 9 dB, strong.*!22222222: signal -16\.5 dB, weak/s,
  );
});

test("draws reported neighbor links when the request page sees the answer", async ({
  page,
}) => {
  const result = neighborReply();
  const history: Command[] = [{ ...result, state: "dispatched", evidence: [] }];
  await mock(page, { history });
  const network_id = result.request.target.network_id;
  const mesh = await serve(page, {
    nodes: [
      radio(NODE, "Fixture Ridge", [-83, 42], {
        network_id,
        native_id: "!12345678",
      }),
      radio("pine", "Pine Ridge", [-83.04, 42.02], {
        network_id,
        native_id: "!11111111",
      }),
      radio("creek", "Creek Gate", null, {
        network_id,
        native_id: "!22222222",
      }),
      radio("old", "Old Station", [-83.01, 42.01], {
        network_id,
        native_id: "!33333333",
      }),
    ],
  });
  await page.goto(
    `/map?selected_kind=node&selected=${NODE}&selected_page=requests`,
  );
  await expect(requestRows(page)).toContainText("Waiting for a reply.");
  const map = page.getByTestId("renderer-surface");
  await expect(map).toHaveAttribute("data-ready", "true");
  await expect(map).toHaveAttribute("data-visible-link-count", "0");
  await openLegend(page);
  await page
    .getByRole("switch", { name: "Radio lines", exact: true })
    .uncheck();
  await page.keyboard.press("Escape");
  mesh.data = {
    ...mesh.data,
    links: ["pine", "creek", "old"].map((transmitter, index) =>
      makeLink(index, {
        transmitter,
        receiver: NODE,
        reporter: NODE,
        evidence: "reported_neighbor",
        observed_at:
          transmitter === "old"
            ? "2026-12-24T11:40:00Z"
            : "2026-12-24T11:58:00Z",
      }),
    ),
  };
  // The command history can catch up before the live workspace stream.
  history[0] = result;
  await expect(requestRows(page)).toContainText("Answered.");
  await expect(map).toHaveAttribute("data-visible-link-count", "1", {
    timeout: 4_000,
  });
  await page
    .getByRole("link", { name: "Show reported connections on the map" })
    .click();
  await expect(selectionPanel(page)).toContainText("Pine Ridge");
  await expect(selectionPanel(page)).toContainText("Creek Gate");
  await expect(selectionPanel(page)).toContainText("No position");
  // This page shows each reported connection, also the older one, with Radio lines off.
  await expect(selectionPanel(page)).toContainText("Old Station");
  await expect(map).toHaveAttribute("data-visible-link-count", "2");
  await capture(page, "reported-connections.png");

  await page.goto(
    `/nodes?selected_kind=node&selected=${NODE}&selected_page=requests`,
  );
  await page
    .getByRole("link", { name: "Show reported connections on the map" })
    .click();
  await expect(page).toHaveURL(/\/map\?.*selected_page=connections/);
  await expect(selectionPanel(page)).toContainText("Pine Ridge");
});

test("distinguishes unknown relays, a missing return path, and a received direct return", async ({
  page,
}) => {
  const reply = (traceroute: RouteReport): CommandEvidence => ({
    kind: "reply",
    source_id: "fictional-radio",
    generation: 2,
    network_id: "fictional-network",
    request_packet_id: 987,
    origin_id: "!12345678",
    destination_id: "!87654321",
    observed_at: "2026-12-24T12:00:01Z",
    ingest_class: "live",
    packet_type: "traceroute",
    payload_decoded: true,
    authenticity: "channel_encrypted",
    via_mqtt: false,
    traceroute,
  });
  const missing = recorded("completed");
  missing.evidence = [
    reply({
      forward: [0xffffffff],
      reverse: [],
      forward_snr_db: [5, null],
      reverse_snr_db: [],
      request_id: 987,
    }),
  ];
  const direct = recorded("completed");
  direct.request = { ...direct.request, id: "fictional-command-2" };
  direct.evidence = [
    reply({
      forward: [],
      reverse: [],
      forward_snr_db: [],
      reverse_snr_db: [null],
      request_id: 987,
    }),
  ];
  await mock(page, { history: [missing, direct] });
  await open(page);
  const rows = requestRows(page);
  await expect(rows.nth(0)).toContainText("There: 1 unknown radio");
  await expect(rows.nth(0)).toContainText("Back: unknown");
  // Without the signal of the last hop, the end of the way is not proven.
  await expect(rows.nth(1)).toContainText("There: the rest is unknown");
  await expect(rows.nth(1)).toContainText("Back: Directly");
  const advanced = await openInspector(page);
  await expect(selectionPanel(page)).not.toContainText("!ffffffff");
  const details = (id: string) =>
    advanced
      .locator("section")
      .filter({ has: page.getByText(id, { exact: true }) });
  const first = details("fictional-command-1");
  await expect(fact(first, "Hops back")).toHaveText("Not received");
  await expect(fact(first, "SNR there")).toHaveText("5 dB, unknown");
  await expect(fact(first, "SNR back")).toHaveText("Not reported");
  const second = details("fictional-command-2");
  await expect(fact(second, "Hops back")).toHaveText("None reported");
  await expect(fact(second, "SNR there")).toHaveText("Not reported");
  await expect(fact(second, "SNR back")).toHaveText("unknown");
});

test("sends on the chosen channel, and records it with the request ID", async ({
  page,
}) => {
  const history = recorded();
  history.request.channel_index = 1;
  await mock(page, { history: [history] });
  await open(page);
  const advanced = await openInspector(page);
  await page
    .getByLabel("Channel", { exact: true })
    .selectOption({ label: "Workshop" });
  await button(page, "Ask").click();
  const dialog = page.getByRole("dialog", { name: "Send this request?" });
  await expect(dialog).toContainText("on channel Workshop");
  await expect(dialog).toContainText("at most 3 hops");
  await page.keyboard.press("Escape");
  await expect(fact(advanced, "Request ID")).toHaveText("fictional-command-1");
  await expect(fact(advanced, "Channel")).toHaveText("Workshop");
  await expect(fact(advanced, "Channels")).toHaveText("Fictional, Workshop");
});

test("says that a request goes over MQTT", async ({ page }) => {
  await mock(page);
  await page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: { ...options(), mqtt_only: true } }),
  );
  await open(page);
  await expect(page.locator("#main")).toContainText(
    "This radio reaches you only over MQTT.",
  );
  await expect(page.locator("#main")).toContainText(
    "A request goes over MQTT and by radio",
  );
  await button(page, "Ask").click();
  const dialog = page.getByRole("dialog", { name: "Send this request?" });
  await expect(dialog).toContainText("on channel Fictional and over MQTT.");
  await expect(dialog).not.toContainText("hops");
});

for (const kind of ["pause", "cancel"] as const)
  test(`recovers the panel when a first ${kind} request is rejected`, async ({
    page,
  }) => {
    await mock(page, { history: [recorded("queued")] });
    const denied = kind === "pause";
    let rejected = 0;
    await page.route(
      denied ? "**/api/v1/commands/control" : "**/api/v1/commands/*/cancel",
      async (route) => {
        if (route.request().method() === "GET") {
          await route.fallback();
          return;
        }
        rejected += 1;
        await route.fulfill({
          status: denied ? 403 : 404,
          contentType: "application/problem+json",
          json: {
            status: denied ? 403 : 404,
            code: denied ? "permission_denied" : "command_not_found",
            detail: "Fictional definite rejection.",
          },
        });
      },
    );
    await open(page);
    if (denied) await openInspector(page);
    await page
      .getByRole("button", {
        name: denied ? "Pause all sending" : "Cancel this request",
        exact: true,
      })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog
      .getByRole("button", {
        name: denied ? "Pause sending" : "Cancel the request",
        exact: true,
      })
      .click();
    await expect(dialog).not.toBeVisible();
    const panel = selectionPanel(page);
    await expect(panel.getByRole("alert").first()).toContainText(
      "Fictional definite rejection.",
    );
    await expect(
      page.getByRole("button", {
        name: "Finish the last change",
        exact: true,
      }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", {
        name: "Ask",
        exact: true,
      }),
    ).toBeEnabled();
    // The reload that follows a rejection must not remove its explanation.
    await expect(panel.getByRole("alert").first()).toContainText(
      "Fictional definite rejection.",
    );
    expect(rejected).toBe(1);
  });

test("keeps an uncertain submission when a later retry is denied permission", async ({
  page,
}) => {
  await mock(page);
  const writes: Array<{ body: CommandSubmitInput; key?: string }> = [];
  await page.route(/\/api\/v1\/commands$/, async (route) => {
    writes.push({
      body: route.request().postDataJSON() as CommandSubmitInput,
      key: route.request().headers()["idempotency-key"],
    });
    if (writes.length === 1) await route.abort("failed");
    else if (writes.length === 2)
      await route.fulfill({
        status: 403,
        contentType: "application/problem+json",
        json: {
          status: 403,
          code: "permission_denied",
          detail: "Fictional permission denial.",
        },
      });
    else await route.fulfill({ status: 202, json: recorded("queued") });
  });
  await open(page);
  const review = page.getByRole("button", {
    name: "Ask",
    exact: true,
  });
  await review.click();
  const dialog = page.getByRole("dialog");
  const confirm = page.getByRole("button", {
    name: "Send the request",
    exact: true,
  });
  await confirm.click();
  await expect(dialog).toContainText("The service could not be reached");
  await confirm.click();
  await expect(dialog).toContainText("Fictional permission denial.");
  await page.keyboard.press("Escape");
  await expect(review).toBeDisabled();
  await page
    .getByRole("button", {
      name: "Finish the last change",
      exact: true,
    })
    .click();
  await confirm.click();
  await expect(selectionPanel(page)).toContainText("BunnyUI has your request");
  expect(writes).toHaveLength(3);
  expect(writes[0]?.key).toBeTruthy();
  for (const write of writes) expect(write).toEqual(writes[0]);
});

/** Let the page replace an expired session with a synthetic one. */

interface CommandWrite {
  path: string;
  body: unknown;
  key: string | undefined;
}

/** Answer each command write with the next reply. Reads keep their own mock. */
async function mockCommandWrites(
  page: Page,
  replies: Array<"lost" | "saved" | 401>,
): Promise<CommandWrite[]> {
  const writes: CommandWrite[] = [];
  await page.route(/\/api\/v1\/commands(?:[/?].*)?$/, async (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      await route.fallback();
      return;
    }
    const path = new URL(request.url()).pathname;
    writes.push({
      path,
      body: request.postDataJSON() as unknown,
      key: request.headers()["idempotency-key"],
    });
    const reply = replies[writes.length - 1];
    if (reply === "lost") await route.abort("failed");
    else if (reply === 401)
      await route.fulfill({
        status: 401,
        contentType: "application/problem+json",
        json: { status: 401, code: "auth_required", detail: "Sign in again." },
      });
    else if (path.endsWith("/control")) await route.fallback();
    else
      await route.fulfill({
        status: 202,
        json: recorded(path.endsWith("/cancel") ? "canceled" : "queued"),
      });
  });
  return writes;
}

const reviewedActions = [
  {
    kind: "diagnostic request",
    opener: "Ask",
    title: "Send this request?",
    action: "Send the request",
    path: "/api/v1/commands",
    done: "BunnyUI has your request.",
  },
  {
    kind: "queue control",
    opener: "Pause all sending",
    title: "Pause all sending?",
    action: "Pause sending",
    path: "/api/v1/commands/control",
    done: "Saved.",
  },
  {
    kind: "queued cancellation",
    opener: "Cancel this request",
    title: "Cancel this request?",
    action: "Cancel the request",
    path: "/api/v1/commands/fictional-command-1/cancel",
    done: "The request is canceled.",
  },
] as const;

for (const { kind, opener, title, action, path, done } of reviewedActions) {
  test(`clears a ${kind} that was rejected before authentication, and starts a new one`, async ({
    page,
  }) => {
    await allowReauthentication(page);
    await mock(page, { history: [recorded("queued")] });
    const writes = await mockCommandWrites(page, [401, "saved"]);
    await open(page);
    await openInspector(page);
    const panel = selectionPanel(page);
    const review = panel.getByRole("button", { name: opener, exact: true });
    const dialog = page.getByRole("dialog", { name: title });
    const confirm = dialog.getByRole("button", { name: action, exact: true });
    await review.click();
    await confirm.click();
    await reauthenticate(page);

    // The review stays open, so that the operator can still retry it.
    await expect(dialog).toBeVisible();
    await expect(confirm).toBeEnabled();
    expect(writes).toHaveLength(1);
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(review).toBeFocused();
    await expect(
      panel.getByRole("button", {
        name: "Finish the last change",
        exact: true,
      }),
    ).toHaveCount(0);
    await expect(panel).not.toContainText("It may already be done");
    await panel.getByLabel("Channel", { exact: true }).selectOption("1");

    await review.click();
    await confirm.click();
    await expect(panel).toContainText(done);
    expect(writes.map((write) => write.path)).toEqual([path, path]);
    expect(writes[0]?.key).toBeTruthy();
    expect(writes[1]?.key).toBeTruthy();
    expect(writes[1]?.key).not.toBe(writes[0]?.key);
    if (path === "/api/v1/commands") {
      expect(writes[0]?.body).toMatchObject({ channel_index: 0 });
      expect(writes[1]?.body).toMatchObject({ channel_index: 1 });
    }
  });

  test(`keeps a lost ${kind} through reauthentication and dismissal`, async ({
    page,
  }) => {
    await allowReauthentication(page);
    await mock(page, { history: [recorded("queued")] });
    const writes = await mockCommandWrites(page, ["lost", 401, "saved"]);
    await open(page);
    await openInspector(page);
    const panel = selectionPanel(page);
    const review = panel.getByRole("button", { name: opener, exact: true });
    const dialog = page.getByRole("dialog", { name: title });
    const confirm = dialog.getByRole("button", { name: action, exact: true });
    const resume = panel.getByRole("button", {
      name: "Finish the last change",
      exact: true,
    });
    await review.click();
    await confirm.click();
    await expect(dialog).toContainText("The service could not be reached");
    await confirm.click();
    await reauthenticate(page);

    await expect(confirm).toBeEnabled();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(resume).toBeFocused();
    await expect(panel).toContainText("It may already be done");
    await expect(review).toBeDisabled();
    await expect(panel.getByLabel("Channel", { exact: true })).toBeDisabled();

    await resume.click();
    await confirm.click();
    await expect(panel).toContainText(done);
    expect(writes).toHaveLength(3);
    expect(writes[0]?.path).toBe(path);
    expect(writes[0]?.key).toBeTruthy();
    for (const write of writes) expect(write).toEqual(writes[0]);
  });
}

test("returns focus to the exact canceled command after a window change", async ({
  page,
}) => {
  const second = recorded("queued");
  second.request = { ...second.request, id: "fictional-command-2" };
  await mock(page, { history: [recorded("queued"), second] });
  await open(page);
  const row = requestRows(page).nth(1);
  await row
    .getByRole("button", { name: "Cancel this request", exact: true })
    .click();
  const dialog = page.getByRole("dialog", {
    name: "Cancel this request?",
  });
  await expect(dialog).toBeVisible();
  await compactInspector(page);
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(
    row.getByRole("button", { name: "Cancel this request", exact: true }),
  ).toBeFocused();
});

test("explains an out-of-filter selection and reloads commands after reauthentication", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "SharedWorker", {
      value: undefined,
      configurable: true,
    });
  });
  await page.route("**/api/v1/events*", (route) => route.abort("failed"));
  await page.route("**/api/v1/auth/login", (route) =>
    route.fulfill({
      json: {
        username: fixtureMetadata.username,
        permissions: ["observe:read", "radio:command", "admin"],
        session_id: "synthetic-reauth-session",
      },
    }),
  );
  await mock(page);
  let reads = 0;
  let expired = false;
  await page.route("**/api/v1/nodes/*/commands/capabilities", async (route) => {
    reads += 1;
    if (!expired) {
      await route.fallback();
      return;
    }
    expired = false;
    await route.fulfill({
      status: 401,
      contentType: "application/problem+json",
      json: { status: 401, code: "auth_required", detail: "Sign in again." },
    });
  });
  await page.route("**/api/v1/nodes/*/identity", (route) =>
    route.fulfill({
      json: {
        node_id: NODE,
        revision: 0,
        public_key: null,
        trust: "unknown",
        conflict: false,
        conflicting_key: null,
        unverified_claim: false,
        updated_at: null,
      },
    }),
  );
  await page.route("**/api/v1/nodes/*/identity/links?*", (route) =>
    route.fulfill({ json: { groups: [], next_after: null } }),
  );
  await open(page);
  const heading = selectionHeading(page);
  for (const [tool, title, change] of [
    ["place", "Place on the map", "move this radio"],
    ["key", "Public key", "choose a key"],
    ["ids", "Previous IDs", "change the links"],
    ["requests", "Remote requests", "send a request"],
  ] as const) {
    await moveTo(
      page,
      `/nodes?protocol=meshcore&selected_kind=node&selected=${NODE}&selected_page=${tool}`,
    );
    await expect(heading).toHaveText(title);
    await expect(
      page.getByText("Your filters leave this out", { exact: true }),
    ).toBeVisible();
    await expect(selectionPanel(page)).toContainText(
      `Clear the filters before you ${change}.`,
    );
    await expect(selectionPanel(page)).not.toContainText("Resume live updates");
  }

  const before = reads;
  expired = true;
  const signIn = await refreshExpiredSession(page);
  await signIn
    .getByLabel("Password", { exact: true })
    .fill("fictional-password");
  await signIn.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(signIn).not.toBeVisible();
  // The first read expired, so only a later one shows that the panel recovered.
  await expect.poll(() => reads).toBeGreaterThanOrEqual(before + 2);

  // A paused view still says so, because resuming it is then the next step.
  await page
    .getByRole("button", { name: "Pause live updates", exact: true })
    .click();
  await expect(selectionPanel(page)).toContainText(
    "Resume live updates before you send a request.",
  );
});

test("requires admin as well as radio permission to change the global pause", async ({
  page,
}) => {
  await mock(page, { paused: true });
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: ["observe:read", "radio:command"] },
    });
  });
  await open(page);
  await expect(
    page.getByLabel("Ask this radio for", { exact: true }),
  ).toBeVisible();
  await expect(selectionPanel(page)).toContainText(
    "An administrator can turn it on.",
  );
  await openInspector(page);
  await expect(
    page.getByRole("button", { name: /^(Pause all|Turn on) sending$/ }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", {
      name: "Ask",
      exact: true,
    }),
  ).toBeDisabled();
});

test("follows a request until its answer, and keeps the older ones that are open", async ({
  page,
}) => {
  const numbered = (number: number, state: Command["state"]): Command => {
    const command = recorded(state);
    command.request = { ...command.request, id: `fictional-command-${number}` };
    return command;
  };
  let state: Command["state"] = "transmitted";
  await mock(page);
  const read: string[] = [];
  await page.route(/\/api\/v1\/commands\?.*$/, (route) => {
    const after = new URL(route.request().url()).searchParams.get("after");
    read.push(after ?? "newest");
    return route.fulfill({
      json: after
        ? { commands: [numbered(1, "no_response")], next_after: null }
        : { commands: [numbered(2, state)], next_after: "synthetic-page-2" },
    });
  });
  await open(page);
  const rows = requestRows(page);
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Sent. Waiting for a reply.");
  await button(page, "Show earlier requests").click();
  await expect(rows).toHaveCount(2);
  await expect(button(page, "Show earlier requests")).toHaveCount(0);

  // Nobody asks for it. The page reads a request that is underway again.
  state = "completed";
  await expect(rows.first()).toContainText("Answered.", { timeout: 10_000 });
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText("No reply in time.");
  await expect(button(page, "Show earlier requests")).toHaveCount(0);
  expect(read.filter((after) => after !== "newest")).toEqual([
    "synthetic-page-2",
  ]);
});

test("opens a page of a radio from its address, and Back and Escape lead to the row that opened it", async ({
  page,
}) => {
  await mock(page);
  await open(page);
  const heading = selectionHeading(page);
  await expect(heading).toBeFocused();
  const address = page.url();
  expect(new URL(address).searchParams.get("selected_page")).toBe("requests");
  const row = page.locator("#radio-tool-requests");
  await expect(backLink(page)).toHaveText("Fixture Ridge");
  await backLink(page).click();
  await expect(heading).toHaveText("Fixture Ridge");
  await expect(row).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(heading).toHaveText("Remote requests");
  await page.keyboard.press("Escape");
  await expect(heading).toHaveText("Fixture Ridge");
  await expect(row).toBeFocused();
  await page.goBack();
  await expect(heading).toHaveText("Remote requests");

  await page.goto(address);
  await expect(heading).toHaveText("Remote requests");
  await expect(button(page, "Ask")).toBeEnabled();
  await backLink(page).click();
  await expect(heading).toHaveText("Fixture Ridge");
  await backLink(page).click();
  await expect(selectionPanel(page)).toHaveCount(0);
  await expect(radioRow(page, /Fixture Ridge/)).toBeFocused();
});
