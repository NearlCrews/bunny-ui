import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { relative, resolve } from "node:path";
import { promisify } from "node:util";
import { expect, test } from "@playwright/test";
import type {
  MqttSource,
  SourceMutation,
} from "../../contracts/foundation-client/types.gen";
import {
  backLink,
  fact,
  openAdvanced,
  openInspector,
  openRadioPage,
} from "../foundation/workspace-controls";

const state = process.env.BUNNY_UI_BROWSER_STATE;
const python = process.env.BUNNY_UI_BROWSER_PYTHON;
if (!state || !python)
  throw new Error("Use the owned synthetic MQTT browser runner");
const metadata: {
  fixture_only: boolean;
  live_mqtt_fixture: boolean;
  origin: string;
  username: string;
  password_file: string;
  setup_token_file: string;
  mqtt_config_file: string;
} = JSON.parse(readFileSync(resolve(state, "browser.json"), "utf8"));
if (
  metadata.fixture_only !== true ||
  metadata.live_mqtt_fixture !== true ||
  new URL(metadata.origin).hostname !== "127.0.0.1" ||
  !/^bunny-ui-mqtt-[a-f0-9]{12}\/connection\.json$/.test(
    relative(
      resolve(".cache/bunny-ui/mqtt-fixtures"),
      metadata.mqtt_config_file,
    ),
  )
)
  throw new Error("Synthetic MQTT application fixture does not match");
const broker: {
  fixture_only: boolean;
  marker: string;
  project: string;
  host: string;
  port: number;
  prefix: string;
  subscriber: string;
  subscriber_password_file: string;
} = JSON.parse(readFileSync(metadata.mqtt_config_file, "utf8"));
if (
  broker.fixture_only !== true ||
  broker.marker !== "bunny-ui-local-mqtt-v1" ||
  !/^bunny-ui-mqtt-[a-f0-9]{12}$/.test(broker.project) ||
  broker.host !== "127.0.0.1" ||
  broker.prefix !== `synthetic/${broker.project}` ||
  resolve(broker.subscriber_password_file) !==
    resolve(metadata.mqtt_config_file, "..", "subscriber.password")
)
  throw new Error("Synthetic MQTT fixture ownership does not match");

test("a saved MQTT source verifies, subscribes, and projects synthetic broker observations through the shared stream", async ({
  context,
  browser,
  page,
  request,
}) => {
  page.setDefaultTimeout(15_000);
  const password = readFileSync(metadata.password_file, "utf8").trim();
  const status = await request.get("/api/v1/setup/status");
  if (!((await status.json()) as { claimed: boolean }).claimed) {
    const setup = await request.post("/api/v1/setup", {
      headers: { Origin: metadata.origin },
      data: {
        setup_token: readFileSync(metadata.setup_token_file, "utf8").trim(),
        username: metadata.username,
        password,
      },
    });
    expect(setup.status()).toBe(200);
  }
  const login = await request.post("/api/v1/auth/login", {
    headers: { Origin: metadata.origin },
    data: { username: metadata.username, password },
  });
  expect(login.status()).toBe(200);
  await context.addCookies((await request.storageState()).cookies);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== metadata.origin && url.protocol !== "blob:")
      await route.abort();
    else await route.continue();
  });
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const sourceName = `Synthetic browser observer ${randomUUID().slice(0, 8)}`;
  const networkName = "Synthetic MQTT browser network";
  await page.goto("/sources/settings/new-server");
  await expect(page.locator("#page-heading")).toHaveText("Custom MQTT server");
  const main = page.locator("#main");
  const field = (name: string) => main.getByLabel(name, { exact: true });
  const press = (name: string) =>
    main.getByRole("button", { name, exact: true }).click();
  await field("Name").fill(sourceName);
  await field("Server").fill(broker.host);
  await field("Topics").fill(`${broker.prefix}/2/e/#`);
  await openAdvanced(page);
  const brokerPassword = readFileSync(
    broker.subscriber_password_file,
    "utf8",
  ).trim();
  await field("Username").fill(broker.subscriber);
  await field("Password").fill(brokerPassword);
  await field("Encrypt the connection").uncheck();
  await field("Port").fill(String(broker.port));
  const meshes = field("Mesh group");
  if (await meshes.count()) await meshes.selectOption({ label: "A new group" });
  await field("Name of the new mesh group").fill(networkName);
  const networkResponse = page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/v1/networks",
  );
  const savedResponse = page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/v1/mqtt/sources",
  );
  await press("Save");
  expect((await networkResponse).status()).toBe(201);
  const saved = await savedResponse;
  expect(saved.status()).toBe(202);
  const receipt = (await saved.json()) as SourceMutation;
  await expect(page.locator("#page-heading")).toHaveText(sourceName);
  const listens = main.getByRole("switch", {
    name: "Listen to this server",
    exact: true,
  });
  await expect(listens).not.toBeChecked();
  await openAdvanced(page);
  await press("Test the connection");
  await expect(
    main
      .getByRole("status")
      .filter({ hasText: "The server accepts the sign-in and the topics." }),
  ).toBeVisible({ timeout: 40_000 });
  await expect(listens).not.toBeChecked();
  const inventory = await request.get("/api/v1/mqtt/sources");
  const rows = (await inventory.json()) as MqttSource[];
  const current = rows.find((row) => row.id === receipt.id);
  expect(current?.settings.enabled).toBe(false);
  expect(JSON.stringify(rows).includes(brokerPassword)).toBe(false);
  await listens.click();
  await expect(listens).toBeChecked();
  await expect(main.getByTestId("source-state")).toContainText("Connected", {
    timeout: 60_000,
  });

  await page.goto("/nodes");
  await expect(page.locator("[data-stream-state]")).toHaveAttribute(
    "data-stream-state",
    "connected",
  );
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  await expect(page.locator(".connection-notice")).not.toContainText(
    "Synthetic replay",
  );
  await page.goto("/traffic");
  await expect(
    page.getByRole("heading", { name: "Traffic", exact: true }),
  ).toBeVisible();
  await page.goto("/links");
  await page.locator("#main details.advanced > summary").click();
  await expect(
    page.getByRole("region", { name: "When BunnyUI was listening" }),
  ).toContainText(sourceName);
  await expect(page.locator(".mesh-coverage")).not.toContainText(
    "Synthetic replay",
  );
  await page.goto("/nodes");
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  const cursorBeforePublish = await page
    .getByTestId("foundation-workspace")
    .getAttribute("data-snapshot-cursor");
  const node = page.locator(".radio-rows").getByRole("button", {
    name: /Synthetic Browser MQTT Node/,
  });
  await expect(node).toHaveCount(0);
  await promisify(execFile)(
    python,
    ["scripts/test_mqtt_browser.py", "publish", "--state", state],
    { cwd: process.cwd(), timeout: 20_000, maxBuffer: 4096 },
  );
  await expect(node).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("foundation-workspace")).not.toHaveAttribute(
    "data-snapshot-cursor",
    cursorBeforePublish ?? "",
  );
  const cdp = await browser.newBrowserCDPSession();
  try {
    const targets = await cdp.send("Target.getTargets");
    expect(
      targets.targetInfos.filter(
        (target) =>
          target.type === "shared_worker" &&
          target.url.startsWith(metadata.origin),
      ),
    ).toHaveLength(1);
  } finally {
    await cdp.detach();
  }
  await node.click();
  const place = await openRadioPage(page, "Place on the map");
  await expect(place).toContainText("Only roughly known");
  await expect(place).toContainText("45.10000, 11.10000");
  const reports = await openInspector(page);
  await expect(fact(reports, "Precision").first()).toHaveText("15 bits");
  await expect(
    fact(reports, "Precision").filter({ hasText: "Unknown" }),
  ).toHaveCount(0);
  await backLink(page).click();
  await expect(fact(await openRadioPage(page, "Details"), "ID")).toHaveText(
    "!12345678",
  );
  expect(pageErrors).toEqual([]);
});
