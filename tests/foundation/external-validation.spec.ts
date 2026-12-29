import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import { openMapOptions, openView } from "./workspace-controls";

const state = process.env.BUNNY_UI_BROWSER_STATE;
if (!state) throw new Error("Use the owned compiled-browser fixture runner");
const metadata: {
  fixture_only: boolean;
  origin: string;
  username: string;
  password_file: string;
  setup_token_file: string;
} = JSON.parse(readFileSync(resolve(state, "browser.json"), "utf8"));
if (!metadata.fixture_only || new URL(metadata.origin).hostname !== "127.0.0.1")
  throw new Error("An isolated loopback fixture is required");

test("marks invalid UTC ranges and focuses their first control in every view", async ({
  page,
}) => {
  await page.goto("/nodes");
  await expect(
    page.getByRole("heading", {
      name: /^(Set up BunnyUI|Sign in to BunnyUI)$/,
    }),
  ).toBeVisible();
  if (await page.getByRole("heading", { name: "Set up BunnyUI" }).isVisible()) {
    await page
      .getByLabel("Setup token")
      .fill(readFileSync(metadata.setup_token_file, "utf8").trim());
    await page.getByLabel("Username", { exact: true }).fill(metadata.username);
    await page
      .getByLabel("Password", { exact: true })
      .fill(readFileSync(metadata.password_file, "utf8").trim());
    await page.getByRole("button", { name: "Create owner account" }).click();
  } else {
    await page.getByLabel("Username", { exact: true }).fill(metadata.username);
    await page
      .getByLabel("Password", { exact: true })
      .fill(readFileSync(metadata.password_file, "utf8").trim());
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
  }
  await expect(page.getByTestId("mesh-workspace")).toHaveAttribute(
    "data-cursor",
    /:/,
  );
  for (const view of ["Traffic", "Nodes", "Map"] as const) {
    await openView(page, view);
    await openMapOptions(page);
    const start = page.getByLabel("From (EST)", { exact: true });
    const end = page.getByLabel("Until (EST)", { exact: true });
    await start.fill("2026-12-24T12:00");
    await end.fill("2026-12-23T12:00");
    await page
      .getByRole("button", { name: "Apply filters", exact: true })
      .click();
    await expect(start).toHaveAttribute("aria-invalid", "true");
    await expect(end).toHaveAttribute("aria-invalid", "true");
    await expect(start).toBeFocused();
    const description = await start.getAttribute("aria-describedby");
    expect(description).toBeTruthy();
    await expect(page.locator(`[id="${description}"]`)).not.toBeEmpty();
    await start.fill("2026-12-22T12:00");
    const loaded = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/workspace" &&
        response.status() === 200,
    );
    await page
      .getByRole("button", { name: "Apply filters", exact: true })
      .click();
    await loaded;
    await openMapOptions(page);
    await expect(start).not.toHaveAttribute("aria-invalid", "true");
    await expect(end).not.toHaveAttribute("aria-invalid", "true");
    if (view === "Map") await page.keyboard.press("Escape");
  }
});
