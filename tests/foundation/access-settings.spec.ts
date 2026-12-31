import { expect, test } from "@playwright/test";
import type { SettingForm } from "../../contracts/foundation-client/types.gen";
import { renewedSignIn } from "./fixture-auth";
import { fakeSetting, home } from "./managed-radio";
import {
  captureReference,
  expectAccessible,
  expectReflow,
} from "./page-checks";

const signIn = renewedSignIn();
test.beforeEach(async ({ context, request }) => {
  await signIn(context, request);
});

const presets = [
  { value: 7, label: "Long Moderate" },
  { value: 0, label: "Long Fast" },
  { value: 4, label: "Medium Fast" },
];
const presetForm: SettingForm = {
  label: "Modem preset",
  hint: "The list goes from the longest range to the fastest. All radios of one mesh need the same preset.",
  saved: "Saved modem preset",
  read: "Read preset from radio",
  review: "Change the modem preset?",
  effect:
    "The radio switches at once. It then hears only radios with the new preset, and radios with the old one no longer hear it. BunnyUI reads the preset back to check it.",
  apply: "Change preset",
  choices: presets,
  recovery:
    "This connection does not use the radio path, so it keeps working. To return to the mesh, choose the earlier preset here or in the phone app.",
  confirm: "0102",
};
const restartForm: SettingForm = {
  label: "What should the radio do?",
  hint: "A restart keeps all settings of the radio.",
  saved: "Starts that the radio counted",
  read: "Read starts from radio",
  review: "Restart this radio?",
  effect:
    "The radio hears and sends nothing until it is back, usually within a minute. Phone apps lose their connection. BunnyUI connects again and checks that the radio counted a new start.",
  apply: "Restart radio",
  choices: [
    { value: 42, label: "Keep running" },
    { value: 43, label: "Restart the radio" },
  ],
  recovery:
    "If the radio does not come back, disconnect its power and its cable, wait a few seconds, and connect them again. If BunnyUI still cannot find it, check its port in the settings of this connection.",
  confirm: "0102",
};

test("explains the way back and waits for the radio's ID before a preset change", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const mock = await fakeSetting(
    page,
    "preset",
    {
      form: presetForm,
      reports: 0,
      text: (value) =>
        presets.find((choice) => choice.value === value)?.label ?? "",
    },
    { saved: 0 },
  );
  await page.goto(home);
  await page.getByRole("link", { name: "Modem preset", exact: true }).click();
  await page
    .getByLabel("Modem preset", { exact: true })
    .selectOption({ label: "Medium Fast" });
  await expectAccessible(page);
  await expectReflow(page);
  const review = page.getByRole("button", { name: "Review changes" });
  await review.click();
  const dialog = page.getByRole("dialog", { name: "Change the modem preset?" });
  await expect(dialog).toContainText(presetForm.effect);
  await expect(dialog).toContainText(presetForm.recovery ?? "");
  const apply = dialog.getByRole("button", { name: "Change preset" });
  const typed = dialog.getByLabel("Type 0102 to confirm");
  await expect(apply).toBeDisabled();
  await typed.fill("0103");
  await expect(apply).toBeDisabled();
  await typed.press("Enter");
  expect(mock.submissions).toEqual([]);
  await typed.fill("0102");
  await expect(apply).toBeEnabled();
  await expectAccessible(page);
  await captureReference(page, "fleet", "preset-review-compact");
  // A second review starts without the text of the first one.
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await review.click();
  await expect(typed).toHaveValue("");
  await expect(apply).toBeDisabled();
  await typed.fill(" 0102 ");
  await apply.click();
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*Medium Fast/,
  );
  expect(mock.submissions).toMatchObject([
    { action: "changes", body: { value: 4, confirmation: " 0102 " } },
  ]);
});

test("restarts a radio once and reports the restart after the radio counted it", async ({
  page,
}) => {
  const mock = await fakeSetting(
    page,
    "restart",
    {
      form: restartForm,
      reports: 42,
      text: (value) => `${value} starts`,
    },
    { saved: 42, restarts: true },
  );
  await page.goto(`${home}/settings/restart`);
  const choice = page.getByLabel("What should the radio do?");
  await expect(choice).toHaveValue("42");
  await choice.selectOption({ label: "Restart the radio" });
  await page.getByRole("button", { name: "Review changes" }).click();
  const dialog = page.getByRole("dialog", { name: "Restart this radio?" });
  await expect(dialog).toContainText("disconnect its power");
  await dialog.getByLabel("Type 0102 to confirm").fill("0102");
  await captureReference(page, "fleet", "restart-review");
  await dialog.getByRole("button", { name: "Restart radio" }).click();
  await expect(
    page.getByText("Saved. Waiting for the radio to restart", { exact: true }),
  ).toBeVisible();
  mock.finish("verified", 43);
  await expect(
    page.getByText("Verified by reading the radio", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".fact-rows")).toContainText(
    /Radio reported\s*43 starts/,
  );
  expect(mock.submissions).toHaveLength(1);
});
