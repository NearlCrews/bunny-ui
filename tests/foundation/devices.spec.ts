import { expect, type Page, test } from "@playwright/test";
import type {
  WebName,
  WebNameInput,
} from "../../contracts/foundation-client/types.gen";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import {
  captureReference,
  expectAccessible,
  expectLargeText,
} from "./page-checks";
import { SOURCE, serveSetup } from "./radio-setup-mock";

/** The page that puts BunnyUI into a tailnet. Every name, link, and account is made up. */

const signIn = renewedSignIn();
const LINK = "https://login.tailscale.com/a/fictional1";
const ADDRESS = "https://bunnyui.fictional-otter.ts.net";
/** The real code of the address, drawn by the service. */
const QR = `<svg xmlns="http://www.w3.org/2000/svg" width="296" height="296" class="segno"><g transform="scale(8)"><path fill="#fff" d="M0 0h37v37h-37z"/><path class="qrline" stroke="#000" d="M4 4.5h7m1 0h2m1 0h1m1 0h2m3 0h1m3 0h7m-29 1h1m5 0h1m4 0h2m1 0h1m2 0h2m1 0h1m1 0h1m5 0h1m-29 1h1m1 0h3m1 0h1m1 0h1m3 0h2m3 0h2m3 0h1m1 0h3m1 0h1m-29 1h1m1 0h3m1 0h1m2 0h1m1 0h1m1 0h3m1 0h3m2 0h1m1 0h3m1 0h1m-29 1h1m1 0h3m1 0h1m4 0h1m1 0h1m3 0h2m3 0h1m1 0h3m1 0h1m-29 1h1m5 0h1m1 0h1m2 0h2m1 0h1m5 0h1m1 0h1m5 0h1m-29 1h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7m-20 1h3m3 0h2m1 0h1m-19 1h1m1 0h1m3 0h2m1 0h2m1 0h3m1 0h1m3 0h1m2 0h1m2 0h1m1 0h1m-29 1h2m5 0h2m2 0h1m3 0h1m1 0h1m1 0h5m3 0h2m-27 1h1m3 0h1m2 0h1m1 0h1m1 0h3m1 0h1m1 0h3m1 0h1m1 0h2m1 0h1m-26 1h3m2 0h2m1 0h2m2 0h1m4 0h2m1 0h3m-26 1h3m3 0h1m1 0h1m1 0h6m2 0h2m2 0h2m4 0h1m-29 1h2m1 0h1m3 0h1m1 0h1m2 0h2m1 0h3m1 0h5m3 0h2m-26 1h2m1 0h2m2 0h2m3 0h3m1 0h1m2 0h2m4 0h1m-27 1h1m1 0h2m2 0h6m2 0h1m1 0h2m1 0h1m1 0h2m-25 1h1m1 0h2m1 0h2m3 0h1m2 0h1m1 0h1m3 0h2m1 0h2m4 0h1m-26 1h3m1 0h3m1 0h2m2 0h3m1 0h2m1 0h2m2 0h3m-29 1h2m2 0h3m1 0h3m1 0h5m2 0h1m1 0h1m2 0h2m2 0h1m-27 1h1m1 0h1m4 0h2m3 0h3m1 0h1m2 0h1m1 0h1m-24 1h2m4 0h2m2 0h5m1 0h1m3 0h6m1 0h1m-20 1h2m1 0h5m2 0h1m1 0h1m3 0h3m1 0h1m-29 1h7m1 0h1m1 0h3m2 0h3m2 0h1m1 0h1m1 0h1m3 0h1m-29 1h1m5 0h1m4 0h1m1 0h1m1 0h1m3 0h2m3 0h1m3 0h1m-29 1h1m1 0h3m1 0h1m2 0h1m2 0h2m1 0h1m3 0h7m2 0h1m-29 1h1m1 0h3m1 0h1m3 0h1m4 0h2m1 0h1m1 0h1m2 0h4m1 0h1m-29 1h1m1 0h3m1 0h1m1 0h1m3 0h4m1 0h1m2 0h2m2 0h1m2 0h2m-29 1h1m5 0h1m2 0h2m2 0h2m1 0h1m3 0h3m1 0h2m-26 1h7m1 0h1m6 0h2m3 0h2m1 0h3m2 0h1"/></g></svg>`;

test.beforeEach(async ({ context, page, request }) => {
  await signIn(context, request);
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === fixtureMetadata.origin
      ? route.continue()
      : route.abort();
  });
});

const fresh: WebName = {
  step: "new",
  title: "Open BunnyUI on your other devices",
  revision: 0,
  label: "bunnyui",
  paragraphs: [
    "Tailscale is a private network for your own devices, and free for personal use. BunnyUI joins it with the name below. Nobody on the public internet can open the page, and you still sign in to BunnyUI.",
    "This name and the name of your Tailscale network go into a public list of certificates.",
  ],
  link: null,
  command: null,
  address: null,
  notice: false,
  fresh: false,
};
const connecting: WebName = {
  ...fresh,
  step: "wait",
  title: "Connecting to Tailscale",
  revision: 1,
  paragraphs: ["This takes a few seconds."],
};
const approve: WebName = {
  ...connecting,
  fresh: true,
  step: "approve",
  title: "Approve BunnyUI in Tailscale",
  paragraphs: [
    "Sign in to Tailscale with the account that you use on your phone, or create one. Then approve BunnyUI there. This continues by itself.",
    "Keep the link to yourself. Whoever opens it can add BunnyUI to their own network.",
  ],
  link: { text: "Open Tailscale", url: LINK },
};
const missing: WebName = {
  ...connecting,
  title: "One thing is missing",
  paragraphs: [
    "Turn on HTTPS certificates at Tailscale, so that the page is encrypted.",
  ],
  link: {
    text: "Open DNS settings at Tailscale",
    url: "https://console.tailscale.com/admin/dns",
  },
};
const ready: WebName = {
  ...connecting,
  step: "ready",
  title: "BunnyUI is ready for your other devices",
  paragraphs: [
    "On your phone, install Tailscale, and sign in with the same account. Then scan this code, or enter the whole address.",
    "Approved by owner@example.com.",
    "Tailscale ends this sign-in on July 9, 2027. To keep the address, open your machines at Tailscale, and choose Disable key expiry for bunnyui.",
  ],
  link: {
    text: "Open machines at Tailscale",
    url: "https://console.tailscale.com/admin/machines",
  },
  address: ADDRESS,
};
const soon: WebName = {
  ...ready,
  title: "Your Tailscale sign-in ends soon",
  paragraphs: [
    "On your phone, install Tailscale, and sign in with the same account. Then scan this code, or enter the whole address.",
    "Approved by owner@example.com.",
    "Tailscale ends this sign-in on January 23, 2027. To keep the address, open your machines at Tailscale, and choose Disable key expiry for bunnyui.",
  ],
  notice: true,
};
const expired: WebName = {
  ...connecting,
  step: "again",
  title: "Approve BunnyUI in Tailscale",
  paragraphs: [
    "Tailscale ended the sign-in of BunnyUI. Approve it again to keep the address.",
  ],
  notice: true,
};
const stopped: WebName = {
  ...connecting,
  step: "stopped",
  title: "The Tailscale part is not running",
  paragraphs: ["Your address does not work now. This command starts it again:"],
  command: "./deploy/compose.sh up",
};
const off: WebName = {
  ...fresh,
  step: "off",
  paragraphs: [
    "BunnyUI runs without its Tailscale part. This command adds it:",
  ],
  command: "./deploy/compose.sh up --tailscale",
};

/** Answer as the service does, and remember each change. */
async function serve(page: Page, initial: WebName) {
  const server = { state: initial, down: false, refuse: "" };
  const writes: (WebNameInput | string)[] = [];
  await page.route("**/api/v1/web-name/qr*", (route) =>
    route.fulfill({ contentType: "image/svg+xml", body: QR }),
  );
  await page.route(/\/api\/v1\/web-name(\?.*)?$/, (route) => {
    const request = route.request();
    if (server.down) return route.abort();
    if (request.method() === "GET")
      return route.fulfill({ json: server.state });
    expect(request.headers()["idempotency-key"]).toMatch(/^[\da-f-]{36}$/);
    if (server.refuse)
      return route.fulfill({
        status: 409,
        json: { code: "web_name_used", detail: server.refuse },
      });
    if (request.method() === "DELETE") {
      writes.push(new URL(request.url()).search);
      server.state = {
        ...connecting,
        step: "leave",
        title: "Leaving Tailscale",
        revision: (server.state.revision ?? 0) + 1,
      };
    } else {
      const body = request.postDataJSON() as WebNameInput;
      writes.push(body);
      expect(body.revision).toBe(server.state.revision);
      server.state = {
        ...connecting,
        label: body.label,
        revision: body.revision + 1,
      };
    }
    return route.fulfill({ json: server.state });
  });
  return { server, writes };
}

async function open(page: Page, initial: WebName) {
  const served = await serve(page, initial);
  await page.goto("/settings/devices");
  const panel = page.locator(".app-panel-content");
  return {
    ...served,
    panel,
    heading: panel.getByRole("heading", { level: 1 }),
  };
}

test("leads from the first press to the address with the keyboard", async ({
  page,
}) => {
  const { server, writes, panel, heading } = await open(page, fresh);
  await expect(heading).toHaveText(fresh.title);
  const name = panel.getByRole("textbox", { name: "Name in Tailscale" });
  await expect(name).toHaveValue("bunnyui");
  // Nothing starts before the press.
  expect(writes).toEqual([]);
  await name.press("Enter");
  await expect(heading).toHaveText("Connecting to Tailscale");
  await expect(heading).toBeFocused();
  expect(writes).toEqual([{ revision: 0, label: "bunnyui", sign_in: true }]);

  server.state = approve;
  const link = panel.getByRole("link", { name: "Open Tailscale" });
  await expect(link).toHaveAttribute("href", LINK);
  await expect(link).toHaveAttribute("rel", "noreferrer");
  await expect(panel.getByRole("status").first()).toContainText(
    "Keep the link to yourself.",
  );
  await link.focus();

  server.state = missing;
  await expect(heading).toHaveText("One thing is missing");
  await expect(
    panel.getByRole("link", { name: "Open DNS settings at Tailscale" }),
  ).toBeVisible();

  server.state = ready;
  await expect(heading).toHaveText(ready.title);
  await expect(panel.getByText(ADDRESS, { exact: true })).toBeVisible();
  await expect(
    panel.getByRole("img", { name: "QR code of the address" }),
  ).toBeVisible();
  await expect(panel.getByText("Approved by owner@example.com.")).toBeVisible();
  expect(writes).toHaveLength(1);
});

test("a new name needs no new sign-in, and a refused one says why", async ({
  page,
}) => {
  const { server, writes, panel, heading } = await open(page, ready);
  const name = panel.getByRole("textbox", { name: "Name in Tailscale" });
  const change = panel.getByRole("button", { name: "Change name" });
  await expect(change).toBeDisabled();
  await name.fill("harbor");
  // The next reads keep what the person types.
  await page.waitForResponse(/\/web-name$/);
  await page.waitForResponse(/\/web-name$/);
  await expect(name).toHaveValue("harbor");
  server.refuse = "A radio already uses this name. Choose a different name.";
  await change.click();
  await expect(panel.getByRole("alert")).toHaveText(server.refuse);
  await expect(name).toHaveValue("harbor");
  server.refuse = "";
  await change.click();
  await expect(heading).toHaveText("Connecting to Tailscale");
  expect(writes).toEqual([{ revision: 1, label: "harbor", sign_in: false }]);
});

test("the removal says what ends, and asks first", async ({ page }) => {
  const { server, writes, panel, heading } = await open(page, ready);
  const remove = panel.getByRole("button", { name: "Remove from Tailscale" });
  await remove.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Remove bunnyui from Tailscale?");
  await expect(dialog).toContainText(
    "Your devices and the Meshtastic app lose the address.",
  );
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(remove).toBeFocused();
  expect(writes).toEqual([]);
  await remove.click();
  await dialog.getByRole("button", { name: "Remove", exact: true }).click();
  await expect(heading).toHaveText("Leaving Tailscale");
  await expect(heading).toBeFocused();
  await expect(remove).toHaveCount(0);
  expect(writes).toEqual(["?revision=1"]);
  server.state = fresh;
  await expect(
    panel.getByRole("button", { name: "Continue with Tailscale" }),
  ).toBeVisible();
});

test("leaving before the approval needs no question", async ({ page }) => {
  const { writes, panel, heading } = await open(page, approve);
  await panel.getByRole("button", { name: "Cancel" }).click();
  await expect(heading).toHaveText("Leaving Tailscale");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(writes).toEqual(["?revision=1"]);
});

test("an ended sign-in shows on every page, and one press asks again", async ({
  page,
}) => {
  const { writes } = await serve(page, expired);
  await page.goto("/map");
  await page.getByRole("link", { name: "Settings, 1 to look at" }).click();
  const panel = page.locator(".app-panel-content");
  await panel
    .getByRole("link", { name: /Other devices.*Approve BunnyUI/ })
    .click();
  await expect(page).toHaveURL(/\/settings\/devices$/);
  await panel.getByRole("button", { name: "Continue with Tailscale" }).click();
  await expect(panel.getByRole("heading", { level: 1 })).toHaveText(
    "Connecting to Tailscale",
  );
  expect(writes).toEqual([{ revision: 1, label: "bunnyui", sign_in: true }]);
});

test("says when BunnyUI does not answer, and goes on by itself", async ({
  page,
}) => {
  const { server } = await serve(page, ready);
  server.down = true;
  await page.goto("/settings/devices");
  const alert = page.locator(".app-panel-content").getByRole("alert");
  await expect(alert).not.toBeEmpty();
  server.down = false;
  await expect(page.getByText(ADDRESS, { exact: true })).toBeVisible();
  await expect(alert).toHaveCount(0);
});

test("the first radio leads to the page, but only while it has no name", async ({
  page,
}) => {
  await serveSetup(page, { direct: "connected" });
  const { server } = await serve(page, fresh);
  await page.goto(`/sources/add/${SOURCE}`);
  const offer = page.getByRole("link", {
    name: "Open it on your phone too (recommended)",
  });
  await expect(offer).toBeVisible();
  await expect(page.getByRole("link", { name: "See my mesh" })).toBeVisible();
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expectAccessible(page);
    await captureReference(page, "devices", `offer-${width}`, false);
  }
  await offer.click();
  await expect(page).toHaveURL(/\/settings\/devices$/);
  server.state = ready;
  await page.goto(`/sources/add/${SOURCE}`);
  await expect(page.getByRole("link", { name: "See my mesh" })).toBeVisible();
  await expect(offer).toHaveCount(0);
});

const STATES = {
  new: fresh,
  approve,
  missing,
  ready,
  soon,
  expired,
  stopped,
  off,
};
for (const [name, state] of Object.entries(STATES))
  test(`fits every window: ${name}`, async ({ page }) => {
    const { heading } = await open(page, state);
    await expect(heading).toHaveText(state.title);
    for (const width of [390, 1440])
      for (const theme of ["light", "dark"] as const) {
        await page.setViewportSize({ width, height: 900 });
        await page.emulateMedia({ colorScheme: theme });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        await expectAccessible(page);
        await captureReference(
          page,
          "devices",
          `${name}-${width}-${theme}`,
          false,
        );
      }
    if (name === "ready") await expectLargeText(page);
  });
