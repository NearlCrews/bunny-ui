import { expect, type Page, test } from "@playwright/test";
import { renewedSignIn } from "./fixture-auth";
import { openMap } from "./radio-mesh";
import { radioRow } from "./workspace-controls";

const signIn = renewedSignIn();
test.beforeEach(({ context, request }) => signIn(context, request));

/** Drops the first requests, as a browser does when the network of the computer changes. */
async function lose(
  page: Page,
  url: string | RegExp,
  times: number,
): Promise<() => number> {
  let requests = 0;
  await page.route(url, async (route) => {
    requests += 1;
    if (requests <= times) await route.abort("failed");
    else await route.continue();
  });
  return () => requests;
}

for (const [name, url] of [
  ["its own part", /\/assets\/AllRadios-[^/]+\.js$/],
  ["the setup check", "**/api/v1/setup/status"],
  ["the sign-in check", "**/api/v1/auth/me"],
] as const)
  test(`shows the radio list after a lost request for ${name}`, async ({
    page,
  }) => {
    const requests = await lose(page, url, 1);
    await page.goto("/nodes");
    await expect(radioRow(page, /Fixture Ridge/)).toBeVisible();
    expect(requests()).toBeGreaterThan(1);
  });

test("starts the map after lost requests for its part", async ({ page }) => {
  // The browser asks twice in one try: once ahead of time, and once to run it.
  const requests = await lose(page, /\/assets\/map-[^/]+\.js$/, 2);
  await openMap(page);
  expect(requests()).toBeGreaterThan(2);
});

test("says that BunnyUI could not connect when every request is lost", async ({
  page,
}) => {
  const requests = await lose(page, "**/api/v1/setup/status", 4);
  await page.goto("/nodes");
  await expect(
    page.getByRole("heading", { name: "BunnyUI could not connect" }),
  ).toBeVisible();
  expect(requests()).toBe(4);
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(radioRow(page, /Fixture Ridge/)).toBeVisible();
});
