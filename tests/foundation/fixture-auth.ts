import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  type APIRequestContext,
  type BrowserContext,
  expect,
  type Page,
} from "@playwright/test";

export const fixtureState = process.env.BUNNY_UI_BROWSER_STATE;
if (!fixtureState)
  throw new Error("Use the owned compiled-browser fixture runner");

export const fixtureMetadata: {
  fixture_only: boolean;
  origin: string;
  username: string;
  password_file: string;
  setup_token_file: string;
} = JSON.parse(readFileSync(resolve(fixtureState, "browser.json"), "utf8"));
if (
  !fixtureMetadata.fixture_only ||
  new URL(fixtureMetadata.origin).hostname !== "127.0.0.1"
)
  throw new Error("An isolated loopback fixture is required");

export const fixturePassword = readFileSync(
  fixtureMetadata.password_file,
  "utf8",
).trim();

export async function signInFixture(request: APIRequestContext) {
  const status = await request.get("/api/v1/setup/status");
  if (!((await status.json()) as { claimed: boolean }).claimed) {
    const setup = await request.post("/api/v1/setup", {
      headers: { Origin: fixtureMetadata.origin },
      data: {
        setup_token: readFileSync(
          fixtureMetadata.setup_token_file,
          "utf8",
        ).trim(),
        username: fixtureMetadata.username,
        password: fixturePassword,
      },
    });
    if (setup.status() !== 200) throw new Error("Fixture owner setup failed");
  }
  const login = await request.post("/api/v1/auth/login", {
    headers: { Origin: fixtureMetadata.origin },
    data: { username: fixtureMetadata.username, password: fixturePassword },
  });
  if (login.status() !== 200) throw new Error("Fixture owner sign-in failed");
  return request.storageState();
}

/**
 * Signs in before a test of a file with many short tests. One session may send 240
 * requests in a minute, and such a file sends more, so every few tests get a new one.
 */
export function renewedSignIn(tests = 4) {
  let started = 0;
  let session: Awaited<ReturnType<typeof signInFixture>>;
  return async (context: BrowserContext, request: APIRequestContext) => {
    if (started % tests === 0) session = await signInFixture(request);
    started += 1;
    await context.addCookies(session.cookies);
  };
}

/** The panel becomes a sheet at this size, and its content stays mounted. */
export async function compactInspector(page: Page): Promise<void> {
  await page.setViewportSize({ width: 320, height: 900 });
  await expect(page.getByTestId("mesh-selection")).toBeVisible();
}

/** Deterministic reauthentication for synthetic reviewed-write UI cases. */
export async function allowReauthentication(page: Page): Promise<void> {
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
        permissions: [
          "observe:read",
          "messages:read",
          "messages:send",
          "radio:command",
          "rules:manage",
          "admin",
        ],
        session_id: "synthetic-reauth-session",
      },
    }),
  );
}

export async function reauthenticate(page: Page): Promise<void> {
  const signIn = page.getByRole("dialog", { name: "Sign in to continue" });
  await expect(signIn).toBeVisible();
  await signIn
    .getByLabel("Password", { exact: true })
    .fill("fictional-password");
  await signIn.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(signIn).not.toBeVisible();
}
