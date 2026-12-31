import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import type {
  Command,
  Movement,
  MovementPage,
  NodeCommandCapabilities,
} from "../../contracts/foundation-client/types.gen";
import { SendingPause, turnOnSending } from "./commands-mock";
import { fixtureMetadata, fixtureState, signInFixture } from "./fixture-auth";
import { expectAccessible, expectReflow, withPermissions } from "./page-checks";
import { NOW, openMap, own, radio, serve } from "./radio-mesh";
import {
  backLink,
  emitEvent,
  moveTo,
  openLegend,
  refreshObservations,
  selectionHeading,
  selectionPanel,
} from "./workspace-controls";

const EPOCH = "12345678-1234-4234-8234-123456789abc";
const COMMAND = "made-up-trace";
const evidence = resolve(fixtureState as string, "packet-view");
let session: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.use({ viewport: { width: 1440, height: 900 }, locale: "en-US" });

test.beforeAll(async ({ request }) => {
  session = await signInFixture(request);
});

test.beforeEach(async ({ context, page }) => {
  await context.addCookies(session.cookies);
  await page.addInitScript(() => {
    localStorage.setItem("bunnyui.basemap", "none");
    // A path is on the map for a moment, so each one is noted when it appears.
    const seen: string[] = [];
    Object.assign(window, { seenPaths: seen });
    new MutationObserver((changes) => {
      for (const { target } of changes) {
        const paths = (target as HTMLElement).dataset.paths;
        if (paths && seen.at(-1) !== paths) seen.push(paths);
      }
    }).observe(document, {
      attributes: true,
      attributeFilter: ["data-paths"],
      subtree: true,
    });
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const secondsAgo = (seconds: number): string =>
  new Date(NOW - seconds * 1_000).toISOString();

const nodes = [
  own,
  radio("creek", "Creek", [-83.05, 42.03]),
  radio("dune", "Dune", [-82.95, 42.03]),
  radio("mill", "Mill", [-82.95, 41.97]),
  radio("lost", "Lost", null),
];

function movement(id: string, extra: Partial<Movement> = {}): Movement {
  return {
    id,
    kind: "message",
    at: secondsAgo(2),
    network_id: "synthetic-net",
    sender: "creek",
    destination: null,
    to_everyone: true,
    hearings: [],
    routes: [],
    ...extra,
  };
}

const heard = (receiver: string, unknown_hops = 0) => ({
  receiver,
  direct: unknown_hops === 0,
  unknown_hops,
  evidence: "local_reception" as const,
});

const direct = movement("direct", { hearings: [heard("own")] });
const relayed = movement("relayed", {
  at: secondsAgo(3),
  sender: "dune",
  hearings: [heard("own", 2)],
});

interface Packets {
  /** What the next read answers. */
  movements: Movement[];
  status: number;
  /** Answers wait for it. */
  held?: Promise<void>;
  /** The query of each read. */
  reads: string[];
}

async function servePackets(
  page: Page,
  movements: Movement[] = [],
): Promise<Packets> {
  const packets: Packets = { movements, status: 200, reads: [] };
  await page.route("**/api/v1/workspace/movements**", async (route) => {
    packets.reads.push(new URL(route.request().url()).search);
    await packets.held;
    const answer: MovementPage = {
      cursor: new Date(NOW).toISOString(),
      movements: packets.movements,
      nodes: [],
      truncated: false,
    };
    await (packets.status === 200
      ? route.fulfill({ json: answer })
      : route.fulfill({
          status: packets.status,
          json: { title: "Failed", detail: "The packets are not available." },
        }));
  });
  return packets;
}

const button = (page: Page) =>
  page.getByRole("button", { name: "Show packets", exact: true });
const note = (page: Page) => page.locator(".packet-note");
const canvas = (page: Page) => page.locator(".packet-canvas");

async function hideTrafficLines(page: Page): Promise<void> {
  await openLegend(page);
  for (const name of ["Radio lines", "MQTT lines"]) {
    await page.getByRole("switch", { name, exact: true }).uncheck();
  }
  await page.keyboard.press("Escape");
}
const seenPaths = (page: Page) =>
  page.evaluate(() => (window as unknown as { seenPaths: string[] }).seenPaths);
const eachPath = async (page: Page) => [
  ...new Set((await seenPaths(page)).flatMap((paths) => paths.split(", "))),
];

async function setHidden(page: Page, hidden: boolean): Promise<void> {
  await page.evaluate((value) => {
    Object.defineProperty(document, "visibilityState", {
      value: value ? "hidden" : "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}

test("costs nothing while it is off, and remembers the choice", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page, [direct]);
  const scripts: string[] = [];
  page.on("request", (request) => {
    if (/Packet(Layer|Feed)/.test(request.url())) scripts.push(request.url());
  });
  await openMap(page);
  await expect(button(page)).toHaveAttribute("aria-pressed", "false");
  const reread = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await reread;
  await expect(note(page)).toHaveCount(0);
  await expect(canvas(page)).toHaveCount(0);
  expect(packets.reads).toEqual([]);
  expect(scripts).toEqual([]);

  await button(page).click();
  await expect(button(page)).toHaveAttribute("aria-pressed", "true");
  await expect(note(page)).toContainText("Creek sent a message");
  await page.reload();
  await expect(button(page)).toHaveAttribute("aria-pressed", "true");
  await expect(note(page)).toBeVisible();

  await button(page).click();
  await expect(note(page)).toHaveCount(0);
  await expect(canvas(page)).toHaveCount(0);
  const reads = packets.reads.length;
  const again = page.waitForResponse("**/api/v1/snapshot");
  await emitEvent(page);
  await again;
  expect(packets.reads).toHaveLength(reads);
  await page.reload();
  await expect(button(page)).toHaveAttribute("aria-pressed", "false");
  expect(packets.reads).toHaveLength(reads);
});

for (const scheme of ["dark", "light"] as const)
  for (const width of [1440, 390])
    test(`draws what the records say, and lists it (${scheme}, ${width})`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.emulateMedia({
        colorScheme: scheme,
        reducedMotion: "no-preference",
      });
      await serve(page, { nodes });
      await servePackets(page, [
        direct,
        relayed,
        // Nobody reported this one, and this one has no place on the map.
        movement("alone", { sender: "mill", at: secondsAgo(4) }),
        movement("lost", {
          sender: "lost",
          at: secondsAgo(5),
          hearings: [heard("own")],
        }),
        movement("old", {
          sender: "mill",
          at: secondsAgo(300),
          hearings: [heard("dune")],
        }),
      ]);
      await openMap(page);
      await button(page).click();
      await expect
        .poll(async () => (await eachPath(page)).sort())
        .toEqual(["creek to own", "dune unknown own"]);
      await expect(note(page)).toContainText(/sent a message/);
      await expectAccessible(page);
      await expectReflow(page);
      // When all of them are through, the map rests.
      await expect(canvas(page)).toHaveAttribute("data-moving", "0", {
        timeout: 20_000,
      });
      expect((await eachPath(page)).sort()).toEqual([
        "creek to own",
        "dune unknown own",
      ]);

      await note(page).click();
      await expect(page).toHaveURL(/\/packets$/);
      await expect(page.locator("#page-heading")).toBeFocused();
      await expect(page.locator(".packet-row")).toHaveText([
        /Creek sent a message\s*Heard directly\s*just now/i,
        /Dune sent a message\s*Through 2 unknown radios/,
        /Mill sent a message\s*To everyone/,
        /Lost sent a message\s*Heard directly\. No position/,
        /Mill sent a message\s*Heard directly by Dune\s*5 min ago/,
      ]);
      await expectAccessible(page);
      await expectReflow(page);
      await backLink(page).click();
      await expect(page).toHaveURL(/\/map$/);
      await expect(note(page)).toBeVisible();
    });

test("shows whom a rule asked until the answer arrives", async ({ page }) => {
  await serve(page, { nodes });
  const request = movement("rule-trace", {
    kind: "route_request",
    at: secondsAgo(0),
    sender: "own",
    destination: "dune",
    to_everyone: false,
    command_id: "rule-trace",
    by_rule: true,
  });
  const packets = await servePackets(page, [request]);
  await openMap(page);
  await button(page).click();
  await expect(canvas(page)).toHaveAttribute("data-asked", "own to dune");
  expect(await eachPath(page)).toEqual([]);

  packets.movements = [
    movement("rule-answer", {
      kind: "route",
      at: secondsAgo(0),
      sender: "dune",
      destination: "own",
      to_everyone: false,
      command_id: "rule-trace",
      by_rule: true,
      routes: [
        {
          direction: "forward",
          complete: true,
          nodes: ["own", "mill", "dune"],
          snr_db: [6, 4],
        },
      ],
    }),
    request,
  ];
  await emitEvent(page);
  await expect(canvas(page)).toHaveAttribute("data-asked", "");
  await expect.poll(() => eachPath(page)).toContain("own to mill");
});

test("plays a rule's traceroute while packets and both traffic lines are off", async ({
  page,
}) => {
  const mesh = await serve(page, { nodes });
  const packets = await servePackets(page);
  await openMap(page);
  await hideTrafficLines(page);
  await expect(button(page)).toHaveAttribute("aria-pressed", "false");
  await expect(note(page)).toHaveCount(0);

  const request = movement("rule-trace", {
    kind: "route_request",
    at: secondsAgo(5),
    sender: "own",
    destination: "dune",
    to_everyone: false,
    command_id: "rule-trace",
    by_rule: true,
  });
  packets.movements = [request];
  mesh.ruleSentAt = request.at;
  await emitEvent(page);
  await expect(canvas(page)).toHaveAttribute("data-asked", "own to dune");
  await expect(note(page)).toContainText("A rule asked Dune for the route");
  expect(packets.reads[0]).toBe("");

  packets.movements = [
    movement("rule-answer", {
      kind: "route",
      at: secondsAgo(0),
      sender: "dune",
      destination: "own",
      to_everyone: false,
      command_id: request.id,
      by_rule: true,
      routes: [
        {
          direction: "forward",
          complete: true,
          nodes: ["own", "mill", "dune"],
        },
      ],
    }),
    direct,
    request,
  ];
  await emitEvent(page);
  await expect(canvas(page)).toHaveAttribute("data-asked", "");
  await expect.poll(() => eachPath(page)).toContain("own to mill");
  await expect(note(page)).toHaveCount(0);
  expect(await eachPath(page)).not.toContain("creek to own");
  await expect(button(page)).toHaveAttribute("aria-pressed", "false");
});

test("draws packets that arrive before the drawing part has loaded", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page, [direct]);
  let load = () => {};
  const held = new Promise<void>((resolve) => {
    load = resolve;
  });
  await page.route(/PacketLayer/, async (route) => {
    await held;
    await route.continue();
  });
  await openMap(page);
  await button(page).click();
  await expect.poll(() => packets.reads.length).toBeGreaterThan(0);
  await expect(canvas(page)).toHaveCount(0);
  load();
  await expect.poll(() => eachPath(page)).toEqual(["creek to own"]);
});

test("opens the list from its address, also when the map does not show packets", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  await page.goto("/packets");
  await expect(page.locator("#page-heading")).toHaveText("Latest packets");
  await expect(page.locator("#main")).toContainText(
    "No messages, routes, or new radios in the last 15 minutes.",
  );
  await expect(button(page)).toHaveAttribute("aria-pressed", "false");

  packets.movements = [direct];
  await emitEvent(page);
  await expect(page.locator(".packet-row")).toHaveCount(1);
  await expect(note(page)).toHaveCount(0);

  packets.status = 503;
  await page.reload();
  await expect(page.locator("#main")).toContainText(
    "The packets could not load",
  );
  packets.status = 200;
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.locator(".packet-row")).toHaveCount(1);
  await expect(page.locator("#main")).not.toContainText(
    "The packets could not load",
  );
  await page.getByRole("link", { name: "Show all traffic" }).click();
  await expect(page).toHaveURL(/\/traffic$/);
});

test("rests during a pause and behind another window, and plays nothing late", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  await openMap(page);
  await button(page).click();
  await expect(note(page)).toContainText("Waiting for the next packet");
  await expect.poll(() => packets.reads.length).toBeGreaterThan(0);

  await page
    .getByRole("button", { name: "Pause live updates", exact: true })
    .click();
  await expect(note(page)).toContainText("Paused");
  let reads = packets.reads.length;
  packets.movements = [direct];
  await emitEvent(page);
  await page.waitForTimeout(2_500);
  expect(packets.reads).toHaveLength(reads);
  await page
    .getByRole("button", { name: "Resume live updates", exact: true })
    .click();
  await expect.poll(() => packets.reads.length).toBeGreaterThan(reads);
  // The first answer after a pause is old news, so it goes only to the list.
  await expect(note(page)).toContainText("Waiting for the next packet");

  await setHidden(page, true);
  reads = packets.reads.length;
  packets.movements = [relayed, direct];
  await emitEvent(page);
  await page.waitForTimeout(2_500);
  expect(packets.reads).toHaveLength(reads);
  await setHidden(page, false);
  await expect.poll(() => packets.reads.length).toBeGreaterThan(reads);
  await expect(note(page)).toContainText("Waiting for the next packet");
  expect(await seenPaths(page)).toEqual([]);

  packets.movements = [
    movement("fresh", { sender: "mill", hearings: [heard("own")] }),
    relayed,
    direct,
  ];
  await emitEvent(page);
  await expect(note(page)).toContainText("Mill sent a message");
  await expect.poll(() => eachPath(page)).toEqual(["mill to own"]);
  await note(page).click();
  await expect(page.locator(".packet-row")).toHaveCount(3);
});

test("shows whole paths without motion when a person wants less of it", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await serve(page, { nodes });
  await servePackets(page, [direct]);
  await openMap(page);
  await button(page).click();
  await expect.poll(() => seenPaths(page)).toEqual(["creek to own"]);
  // It stays long enough to be read, and then it is gone.
  await expect(canvas(page)).toHaveAttribute("data-paths", "");
  await expect(note(page)).toContainText("Creek sent a message");
});

test("forgets the packets with the permission to observe", async ({ page }) => {
  const permissions = ["observe:read"];
  await withPermissions(page, permissions);
  await serve(page, { nodes });
  const packets = await servePackets(page, [direct]);
  await openMap(page);
  await button(page).click();
  await expect(note(page)).toContainText("Creek sent a message");

  permissions.pop();
  await refreshObservations(page);
  const main = page.locator("#main");
  await expect(main).toContainText(
    "This page needs an account that can see radios and the map.",
  );
  await expect(note(page)).toHaveCount(0);
  const reads = packets.reads.length;
  await moveTo(page, "/packets");
  await expect(main).toContainText(
    "This page needs an account that can see radios and the map.",
  );
  await expect(page.locator(".packet-row")).toHaveCount(0);
  expect(packets.reads).toHaveLength(reads);

  // When the permission is back, only a new answer fills the list.
  let release = () => {};
  packets.held = new Promise((resolve) => {
    release = resolve;
  });
  permissions.push("observe:read");
  await page
    .getByRole("button", { name: "Check access again", exact: true })
    .click();
  await expect.poll(() => packets.reads.length).toBeGreaterThan(reads);
  await expect(main).toContainText("Loading…");
  await expect(page.locator(".packet-row")).toHaveCount(0);
  release();
  await expect(page.locator(".packet-row")).toHaveCount(1);
});

interface Request {
  state: Command["state"];
  evidence: Record<string, unknown>[];
  changedAt: string;
  submitted: Record<string, unknown>[];
}

async function serveTrace(
  page: Page,
  paused = false,
  refusal: string | null = null,
  mqttOnly = refusal !== null,
): Promise<Request & { capabilities: NodeCommandCapabilities }> {
  const request: Request = {
    state: "queued",
    evidence: [],
    changedAt: secondsAgo(0),
    submitted: [],
  };
  const capabilities: NodeCommandCapabilities = {
    node_id: "dune",
    native_id: "!12345678",
    network_id: "synthetic-net",
    protocol: "meshtastic",
    mqtt_only: mqttOnly,
    identity_review_needed: false,
    reason: refusal,
    sources_truncated: false,
    epoch: EPOCH,
    sources: [
      {
        id: "src-1",
        name: "Attic",
        physical_id: "!87654321",
        ready: true,
        reason: null,
        hop_limit: 3,
        channel_indices: [1, 0],
      },
    ],
  };
  const command = () => ({
    request: {
      id: COMMAND,
      operation: "traceroute",
      target: { native_id: "!12345678" },
    },
    state: request.state,
    changed_at: request.changedAt,
    reason: null,
    evidence: request.evidence,
  });
  await page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: capabilities }),
  );
  await page.route("**/api/v1/commands/control", (route) =>
    route.fulfill({ json: { epoch: EPOCH, paused, revision: 1 } }),
  );
  await page.route(/\/api\/v1\/commands(?:\?.*)?$/, async (route) => {
    if (route.request().method() === "POST") {
      request.submitted.push(route.request().postDataJSON());
      await route.fulfill({ status: 202, json: command() });
    } else await route.fulfill({ json: { commands: [], next_after: null } });
  });
  await page.route(`**/api/v1/commands/${COMMAND}`, (route) =>
    route.fulfill({ json: command() }),
  );
  return Object.assign(request, { capabilities });
}

const answer = movement("answer", {
  kind: "route",
  sender: "dune",
  destination: "own",
  to_everyone: false,
  command_id: COMMAND,
  hearings: [heard("own")],
  routes: [
    {
      direction: "forward",
      nodes: ["own", "mill", "dune"],
      complete: true,
      evidence: "traceroute",
      snr_db: [6, -17.25],
    },
    {
      direction: "reverse",
      nodes: ["dune", null, "creek", "own"],
      complete: true,
      evidence: "traceroute",
      snr_db: [-8, null, 3.5],
    },
  ],
});

async function openDune(page: Page): Promise<void> {
  await page.goto("/map?selected_kind=node&selected=dune");
  await expect(selectionHeading(page)).toHaveText("Dune");
}
const ask = (page: Page) =>
  selectionPanel(page).getByRole("button", {
    name: "Send traceroute over radio",
    exact: true,
  });

const traceReview = (page: Page) =>
  page.getByRole("dialog", { name: "Send a traceroute?" });

const confirmTrace = (page: Page) =>
  traceReview(page)
    .getByRole("button", { name: "Send traceroute", exact: true })
    .click();

test("says that the traceroute choices are loading while a request is lost", async ({
  page,
}) => {
  await serve(page, { nodes });
  await servePackets(page);
  await serveTrace(page);
  let lost = true;
  await page.route("**/assets/TraceChoices-*.js", async (route) => {
    if (lost) await route.abort("failed");
    else await route.continue();
  });
  await openDune(page);
  await ask(page).click();
  await expect(
    selectionPanel(page).getByText("Loading traceroute choices…"),
  ).toBeVisible();
  lost = false;
  await expect(traceReview(page)).toBeVisible();
});

test("reviews the selected radio and channel before sending a traceroute", async ({
  page,
}) => {
  await serve(page, { nodes });
  await servePackets(page);
  const request = await serveTrace(page);
  const [initialSender] = request.capabilities.sources;
  if (!initialSender)
    throw new Error("The fictional traceroute needs a sender");
  request.capabilities.sources.push({
    ...initialSender,
    id: "src-2",
    name: "Shed",
    physical_id: "!11111111",
    channel_names: { "1": "Workshop" },
  });
  await openDune(page);
  await ask(page).click();
  await traceReview(page).getByLabel("Sending radio").selectOption("src-2");
  await traceReview(page)
    .getByLabel("Channel", { exact: true })
    .selectOption("1");
  expect(request.submitted).toEqual([]);
  mkdirSync(evidence, { recursive: true });
  await page.screenshot({ path: resolve(evidence, "traceroute-choices.png") });
  await confirmTrace(page);
  await expect
    .poll(() => request.submitted)
    .toEqual([
      expect.objectContaining({ source_id: "src-2", channel_index: 1 }),
    ]);
});

test("rechecks the reviewed channel before any traceroute goes out", async ({
  page,
}) => {
  await serve(page, { nodes });
  await servePackets(page);
  const request = await serveTrace(page);
  const [initialSender] = request.capabilities.sources;
  if (!initialSender)
    throw new Error("The fictional traceroute needs a sender");
  await openDune(page);
  await ask(page).click();
  await traceReview(page)
    .getByLabel("Channel", { exact: true })
    .selectOption("1");
  initialSender.channel_indices = [0];
  await confirmTrace(page);
  await expect(selectionPanel(page)).toContainText("The channel changed.");
  expect(request.submitted).toEqual([]);
});

for (const width of [1440, 390])
  test(`traces a route, and plays it only after its answer (${width})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await serve(page, { nodes });
    const packets = await servePackets(page);
    const request = await serveTrace(page);
    await openDune(page);
    await ask(page).click();
    await confirmTrace(page);
    const panel = selectionPanel(page);
    await expect(
      panel.getByRole("heading", { name: "Route", exact: true }),
    ).toBeFocused();
    await expect(panel).toContainText("Waiting to ask Dune.");
    await expect
      .poll(() => request.submitted)
      .toEqual([
        expect.objectContaining({
          node_id: "dune",
          source_id: "src-1",
          operation: "traceroute",
          epoch: EPOCH,
          channel_index: 0,
        }),
      ]);
    request.state = "transmitted";
    await expect(panel).toContainText("Asking Dune for the route.");
    await expect(canvas(page)).toHaveAttribute("data-trace", "asked");
    await expectAccessible(page);
    // A question is not a path, and the view for all packets stays off.
    expect(await seenPaths(page)).toEqual([]);
    expect(packets.reads).toEqual([]);
    await expect(note(page)).toHaveCount(0);

    packets.movements = [answer];
    request.state = "completed";
    await expect(canvas(page)).toHaveAttribute("data-trace", "answered");
    await expect(canvas(page)).toHaveAttribute(
      "data-paths",
      "own to mill, mill to dune, dune unknown creek, creek to own",
    );
    await expect(panel.locator(".trace-route li")).toHaveText([
      /^There: Mill\s*Attic to Mill: signal 6 dB, strong\s*Mill to Dune: signal -17.25 dB, weak$/,
      /^Back: 1 unknown radio, then Creek\s*Dune to 1 unknown radio: signal -8 dB\s*1 unknown radio to Creek: signal unknown\s*Creek to Attic: signal 3.5 dB, strong$/,
    ]);
    if (width === 390)
      await page.getByLabel("Map tools", { exact: true }).click();
    await expect(button(page)).toHaveAttribute("aria-pressed", "false");
    await expectAccessible(page);
    await expectReflow(page);
    await panel
      .getByRole("button", { name: "Show it again", exact: true })
      .click();
    expect(request.submitted).toHaveLength(1);

    // The route belongs to the page of its radio.
    await backLink(page).click();
    await expect(canvas(page)).toHaveCount(0);
    await moveTo(page, "/map?selected_kind=node&selected=dune");
    await expect(panel.locator(".trace-route li")).toHaveCount(2);
    await expect(canvas(page)).toHaveAttribute("data-trace", "answered");
    expect(request.submitted).toHaveLength(1);
  });

for (const [state, words] of [
  [
    "no_response",
    "Dune did not answer. BunnyUI cannot tell how far the request got.",
  ],
  ["rejected", "Your radio did not accept the request."],
  ["expired", "The request was not sent in time."],
] as const)
  test(`draws no route when the request ends as ${state}`, async ({ page }) => {
    await serve(page, { nodes });
    await servePackets(page);
    const request = await serveTrace(page);
    request.state = state;
    await openDune(page);
    await ask(page).click();
    await confirmTrace(page);
    await expect(selectionPanel(page)).toContainText(words, {
      timeout: 20_000,
    });
    // The question on the map ends as a lost one, and not as a route.
    await expect(canvas(page)).toHaveAttribute("data-trace", "lost");
    expect(await seenPaths(page)).toEqual([]);
    await expect(
      selectionPanel(page).getByRole("button", {
        name: "Show it again",
        exact: true,
      }),
    ).toHaveCount(0);
    await selectionPanel(page)
      .getByRole("button", { name: "Send it again", exact: true })
      .click();
    await confirmTrace(page);
    await expect.poll(() => request.submitted.length).toBe(2);
    // The button went away for a moment, so the focus is on the result.
    await expect(
      selectionPanel(page).getByRole("heading", { name: "Route" }),
    ).toBeFocused();
  });

test("says who refused a request, and what an answer without a route means", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  request.state = "rejected";
  request.evidence = [
    { kind: "routing_error", origin_id: "!12345678", error_code: "no_channel" },
  ];
  await openDune(page);
  const panel = selectionPanel(page);
  await ask(page).click();
  await confirmTrace(page);
  await expect(panel).toContainText("The other radio refused the request.");

  request.state = "completed";
  request.evidence = [];
  packets.status = 503;
  await panel
    .getByRole("button", { name: "Send it again", exact: true })
    .click();
  await confirmTrace(page);
  await expect(panel).toContainText(
    "Dune answered, but BunnyUI could not read the route.",
    { timeout: 20_000 },
  );
  packets.status = 200;
  packets.movements = [{ ...answer, kind: "answer", routes: [] }];
  const again = panel.getByRole("button", { name: "Load it again" });
  await again.click();
  await expect(panel).toContainText(
    "Dune answered, but the reply did not include the route.",
  );
  await expect(again).toHaveCount(0);
  await expect(panel.getByRole("heading", { name: "Route" })).toBeFocused();
  // Reading the answer again uses no time on the air.
  expect(request.submitted).toHaveLength(2);

  // The server lists 15 minutes, so reading an older answer again cannot help.
  request.changedAt = secondsAgo(16 * 60);
  packets.movements = [];
  await panel
    .getByRole("button", { name: "Send it again", exact: true })
    .click();
  await confirmTrace(page);
  await expect(panel).toContainText(
    "Dune answered, but BunnyUI no longer has the route.",
    { timeout: 20_000 },
  );
  await expect(again).toHaveCount(0);
  expect(await seenPaths(page)).toEqual([]);
});

test("sends nothing for a person whose access ended after the press", async ({
  page,
}) => {
  const permissions = ["observe:read", "radio:command"];
  await withPermissions(page, permissions);
  await serve(page, { nodes });
  await servePackets(page);
  const request = await serveTrace(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/assets/TraceRoute-*.js", async (route) => {
    await held;
    await route.fallback();
  });
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  await backLink(page).click();
  permissions.length = 0;
  await refreshObservations(page);
  await expect(page.locator("#main")).toContainText(
    "This page needs an account that can see radios and the map.",
  );
  const loaded = page.waitForResponse("**/assets/TraceRoute-*.js");
  release();
  await loaded;
  await page.waitForTimeout(500);
  expect(request.submitted).toEqual([]);
});

test("says why a radio that only MQTT reaches cannot be asked", async ({
  page,
}) => {
  await serve(page, { nodes });
  await servePackets(page);
  const request = await serveTrace(page, false, "no_command_radio_selected");
  await openDune(page);
  await ask(page).click();
  const panel = traceReview(page);
  await expect(panel).toContainText(
    "BunnyUI sent nothing. This radio reaches you only over MQTT, and BunnyUI is not allowed to ask over MQTT yet.",
  );
  await expect(
    panel.getByRole("link", { name: "Open the settings of your radio" }),
  ).toHaveAttribute("href", "/sources/settings/src-1");
  await expect(
    panel.getByRole("button", { name: "Send traceroute", exact: true }),
  ).toBeDisabled();
  expect(request.submitted).toEqual([]);
});

test("names MQTT for a radio and a route that came over MQTT", async ({
  page,
}) => {
  await serve(page, {
    nodes: nodes.map((node) =>
      node.id === "dune" ? { ...node, heard_via: "internet" } : node,
    ),
  });
  const packets = await servePackets(page);
  const request = await serveTrace(page, false, null, true);
  const hop = { complete: true, snr_db: [null], mqtt: [true] };
  packets.movements = [
    {
      ...answer,
      routes: [
        { ...hop, direction: "forward", nodes: ["own", "dune"] },
        { ...hop, direction: "reverse", nodes: ["dune", "own"] },
      ],
    },
  ];
  request.state = "completed";
  await openDune(page);
  const panel = selectionPanel(page);
  await expect(panel).toContainText("Over MQTT");
  await expect(ask(page)).toHaveCount(0);
  await panel
    .getByRole("button", { name: "Send traceroute over MQTT" })
    .click();
  await confirmTrace(page);
  await expect(panel.locator(".trace-route li")).toHaveText([
    "There: Over MQTT",
    "Back: Over MQTT",
  ]);
  await expect(panel).not.toContainText("Signal unknown");
  const samples = panel.locator(".trace-route .line-sample");
  await expect(samples).toHaveCount(2);
  for (const sample of await samples.all())
    await expect(sample.locator("path").first()).toHaveCSS(
      "stroke-dasharray",
      /^0/,
    );
  await expectAccessible(page);
});

/** The colors of the person's lines, those of the open radio, and the others. */
const ownerColors = (page: Page) =>
  page.evaluate(() => {
    const colorOf = (token: string): string => {
      const probe = document.createElement("span");
      probe.style.color = `var(${token})`;
      document.body.append(probe);
      const { color } = getComputedStyle(probe);
      probe.remove();
      return color;
    };
    return {
      own: colorOf("--color-map-line"),
      opened: colorOf("--color-map-lineOpened"),
      other: colorOf("--color-map-lineOther"),
    };
  });

test("shows each kind of line beside one sentence for a whole direction", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  packets.movements = [
    {
      ...answer,
      routes: [
        {
          direction: "forward",
          complete: true,
          nodes: ["own", "mill", "creek", "dune"],
          snr_db: [null, null, null],
        },
      ],
    },
  ];
  request.state = "completed";
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  const row = selectionPanel(page).locator(".trace-route p");
  await expect(row).toHaveText(["Signal unknown"]);
  const { own, opened, other } = await ownerColors(page);
  const samples = row.locator(".line-sample");
  await expect(samples).toHaveCount(3);
  for (const [index, color] of [own, other, opened].entries())
    await expect(samples.nth(index).locator("path").first()).toHaveCSS(
      "stroke",
      color,
    );
});

test("draws radio and MQTT traceroute hops with both traffic lines off", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  packets.movements = [
    {
      ...answer,
      routes: [
        {
          direction: "forward",
          complete: true,
          nodes: ["own", "mill", "dune"],
          snr_db: [6, null],
          mqtt: [false, true],
        },
        {
          direction: "reverse",
          complete: true,
          nodes: ["dune", "creek", "own"],
          snr_db: [null, -3],
          mqtt: [true, false],
        },
      ],
    },
  ];
  request.state = "completed";
  await openDune(page);
  await hideTrafficLines(page);
  await ask(page).click();
  await confirmTrace(page);
  await expect(canvas(page)).toHaveAttribute(
    "data-paths",
    "own to mill, mill mqtt dune, dune mqtt creek, creek to own",
  );
  const route = selectionPanel(page).locator(".trace-route");
  await expect(route.locator("p")).toHaveText([
    "Attic to Mill: signal 6 dB, strong",
    "Mill to Dune: over MQTT",
    "Dune to Creek: over MQTT",
    /^Creek to Attic: signal -3 dB/,
  ]);
  const samples = route.locator("p > .line-sample");
  const { own, opened } = await ownerColors(page);
  expect(own).not.toBe(opened);
  await expect(samples).toHaveCount(4);
  for (const [index, [mqtt, color]] of (
    [
      [false, own],
      [true, opened],
      [true, opened],
      [false, own],
    ] as const
  ).entries()) {
    await expect(samples.nth(index)).toHaveAttribute("aria-hidden", "true");
    const line = samples.nth(index).locator("path").first();
    await expect(line).toHaveCSS("stroke-dasharray", mqtt ? /^0/ : "none");
    await expect(line).toHaveCSS("stroke", color);
  }
  await expectAccessible(page);
});

test("shows the native ID of an unnamed relay and marks a missing ID unknown", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  packets.movements = [
    {
      ...answer,
      routes: [
        {
          direction: "forward",
          complete: true,
          nodes: ["own", "unnamed-relay", null, "dune"],
          native_ids: ["!11111111", "!abc12345", null, "!33333333"],
          snr_db: [6, null, null],
        },
      ],
    },
  ];
  request.state = "completed";
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  const route = selectionPanel(page).locator(".trace-route");
  await expect(route).toContainText("There: !abc12345, then 1 unknown radio");
});

for (const scheme of ["dark", "light"] as const)
  test(`carries a route over radios without a position (${scheme})`, async ({
    page,
  }) => {
    await page.emulateMedia({
      colorScheme: scheme,
      reducedMotion: "no-preference",
    });
    await serve(page, { nodes });
    const packets = await servePackets(page);
    const request = await serveTrace(page);
    packets.movements = [
      {
        ...answer,
        routes: [
          {
            direction: "forward",
            complete: true,
            nodes: [
              "own",
              "mill",
              "relay-one",
              "creek",
              "lost",
              "relay",
              "dune",
            ],
            native_ids: [
              "!11111111",
              "!22222222",
              "!abc12345",
              "!44444444",
              "!55555555",
              "!abc67890",
              "!33333333",
            ],
            mqtt: [true, false, false, false, false, false],
            snr_db: [null, -13, 4.5, -18.5, 6, 6],
          },
          {
            direction: "reverse",
            complete: true,
            nodes: ["dune", "own"],
            mqtt: [true],
          },
        ],
      },
    ];
    request.state = "completed";
    await openDune(page);
    await ask(page).click();
    await confirmTrace(page);
    await expect(canvas(page)).toHaveAttribute(
      "data-paths",
      "own mqtt mill, mill over 1 to creek, creek over 2 to dune, dune mqtt own",
    );
    await expect(selectionPanel(page)).toContainText(
      "3 of these radios are not on the map. A dashed line with a label passes over the gap.",
    );
    // The route has stopped moving, so the picture shows how it stays.
    await page.waitForTimeout(8_000);
    mkdirSync(evidence, { recursive: true });
    await page.screenshot({
      path: resolve(evidence, `route-over-gaps-${scheme}.png`),
    });
  });

test("checks a pending traceroute again after status reads fail without sending twice", async ({
  page,
}) => {
  await serve(page, { nodes });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  await page.route(`**/api/v1/commands/${COMMAND}`, (route) =>
    route.fulfill({ status: 503, json: {} }),
  );
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  const check = page.getByRole("button", { name: "Check request again" });
  await expect(check).toBeVisible();
  // An answer can still come, so the question stays on the map.
  await expect(canvas(page)).toHaveAttribute("data-trace", "asked");
  await page.route(`**/api/v1/commands/${COMMAND}`, (route) =>
    route.fulfill({
      json: {
        request: { id: COMMAND },
        state: "completed",
        changed_at: secondsAgo(0),
      },
    }),
  );
  packets.movements = [answer];
  await check.click();
  await expect(selectionPanel(page).locator(".trace-route")).toContainText(
    "There:",
  );
  expect(request.submitted).toHaveLength(1);
});

test("names the way that a request takes, not the way of the last packet", async ({
  page,
}) => {
  // Heard over MQTT a moment ago, and by radio before that: the request goes by radio.
  await serve(page, {
    nodes: nodes.map((node) =>
      node.id === "dune" ? { ...node, heard_via: "internet" } : node,
    ),
  });
  await servePackets(page);
  await serveTrace(page);
  await openDune(page);
  await expect(ask(page)).toBeVisible();
  await expect(selectionPanel(page)).toContainText("Over MQTT");
});

test("asks nothing while sending is paused", async ({ page }) => {
  await serve(page, { nodes });
  await servePackets(page);
  const request = await serveTrace(page, true);
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  await expect(selectionPanel(page)).toContainText("All sending is paused");
  expect(request.submitted).toEqual([]);

  // To turn on sending asks for nothing by itself. The person asks again.
  await new SendingPause().install(page);
  await turnOnSending(page);
  await expect(selectionPanel(page)).toContainText("Sending is on now.");
  await expect(
    page.getByRole("heading", { name: "Route", exact: true }),
  ).toBeFocused();
  expect(request.submitted).toEqual([]);
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await confirmTrace(page);
  await expect.poll(() => request.submitted.length).toBe(1);
});

test("keeps the map usable with 5,000 radios and 20 packets a second", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  const many = Array.from({ length: 5_000 }, (_, index) =>
    radio(`field-${index}`, `Field ${index}`, [
      -83.5 + (index % 100) * 0.01,
      41.75 + Math.floor(index / 100) * 0.01,
    ]),
  );
  await serve(page, { nodes: [own, ...many] });
  const packets = await servePackets(page);
  await openMap(page);
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-node-count",
    "5001",
  );
  /** Moves the map all the time, and says how long its slowest frame took. */
  const move = (milliseconds: number) =>
    page
      .locator(".renderer-canvas canvas")
      .first()
      .evaluate(async (map: HTMLElement, duration) => {
        map.focus();
        const start = performance.now();
        let last = start;
        let longest = 0;
        let frames = 0;
        for (let step = 0; last - start < duration; step += 1) {
          if (step % 20 === 0)
            map.dispatchEvent(
              new KeyboardEvent("keydown", {
                key: step % 40 ? "ArrowLeft" : "ArrowRight",
                keyCode: step % 40 ? 37 : 39,
                bubbles: true,
              }),
            );
          await new Promise((done) => requestAnimationFrame(done));
          const now = performance.now();
          longest = Math.max(longest, now - last);
          last = now;
          frames += 1;
        }
        return {
          longest: Math.round(longest),
          average: Math.round((last - start) / frames),
        };
      }, milliseconds);
  const off = await move(4_000);
  expect(packets.reads).toEqual([]);

  await button(page).click();
  await expect.poll(() => packets.reads.length).toBeGreaterThan(0);
  // The mesh reports something new all the time, 20 packets in each second.
  let serial = 0;
  let sending = true;
  const mesh = (async () => {
    while (sending) {
      packets.movements = [
        ...Array.from({ length: 20 }, () => {
          serial += 1;
          return movement(`packet-${String(serial).padStart(6, "0")}`, {
            sender: `field-${(serial * 37) % 5_000}`,
            hearings: [heard("own", serial % 3)],
          });
        }).reverse(),
        ...packets.movements,
      ].slice(0, 200);
      await emitEvent(page);
      await page.waitForTimeout(1_000);
    }
  })();
  await expect(note(page)).toContainText("more messages");
  const readsBefore = packets.reads.length;
  const on = await move(8_000);
  const reads = packets.reads.length - readsBefore;
  const moving = Number(await canvas(page).getAttribute("data-moving"));
  sending = false;
  await mesh;
  mkdirSync(evidence, { recursive: true });
  writeFileSync(
    resolve(evidence, "packet-measurements.json"),
    JSON.stringify({ off, on, reads, packets: serial }, null, 2),
  );
  expect(serial).toBeGreaterThan(100);
  expect(moving).toBeGreaterThan(0);
  expect(moving).toBeLessThanOrEqual(3);
  // However much arrives, BunnyUI reads at most every two seconds.
  expect(reads).toBeLessThanOrEqual(5);
  expect(on.longest).toBeLessThan(1_000);
  await note(page).click();
  await expect(page.locator(".packet-row")).toHaveCount(20);
});

test("shows the signal of a direct route, and why it is not on the map", async ({
  page,
}) => {
  await serve(page, {
    nodes: nodes.map((node) =>
      node.id === "own" ? { ...node, position: null } : node,
    ),
  });
  const packets = await servePackets(page);
  const request = await serveTrace(page);
  packets.movements = [
    {
      ...answer,
      routes: [
        {
          direction: "forward",
          nodes: ["own", "dune"],
          complete: true,
          snr_db: [6],
        },
        { direction: "reverse", nodes: ["dune", "own"], complete: true },
      ],
    },
  ];
  request.state = "completed";
  await openDune(page);
  await ask(page).click();
  await confirmTrace(page);
  const panel = selectionPanel(page);
  await expect(panel.locator(".trace-route li")).toHaveText([
    /^There: Directly\s*Signal 6 dB, strong$/,
    /^Back: Directly\s*Signal unknown$/,
  ]);
  await expect(
    panel.getByText(
      "Attic is not on the map, so not all of the route is drawn.",
      {
        exact: true,
      },
    ),
  ).toBeVisible();
  await panel.getByText("Hop evidence", { exact: true }).click();
  await expect(
    panel.getByRole("region", { name: "Outbound hops" }),
  ).toContainText("Dune reported signal 6 dB, strong");
  await expect(
    panel.getByRole("region", { name: "Return hops" }),
  ).toContainText("Signal unknown. This trace has no usable reading");
  mkdirSync(evidence, { recursive: true });
  await page.screenshot({ path: resolve(evidence, "hop-evidence.png") });
  await expectAccessible(page);
});
