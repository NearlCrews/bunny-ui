import { expect, test } from "@playwright/test";
import { WeatherPlaces } from "./analysis-mock";
import { fixtureMetadata, renewedSignIn } from "./fixture-auth";
import { radio, serve } from "./radio-mesh";
import { problem } from "./rules-mock";

const signIn = renewedSignIn();

test("leaves a failed place error on the form when canceling", async ({
  context,
  page,
  request,
}) => {
  await signIn(context, request);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
  await new WeatherPlaces().install(page);
  await serve(page, {
    nodes: [radio("own", "Attic", [-83.04, 42], { own_source_id: "src-1" })],
  });
  const message = "Choose another name for the place.";
  await page.route("**/api/v1/weather/sites", (route) =>
    problem(route, 409, "duplicate_place", message),
  );
  await page.goto("/settings/analysis/new-place");
  await page.getByRole("button", { name: "Add place", exact: true }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: message }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(page.locator("#page-heading")).toHaveText("AI and weather");
  await expect(
    page.getByRole("heading", { name: "Weather", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("alert").filter({ hasText: message }),
  ).toHaveCount(0);
});
