import { BrowserChoice } from "./browser-choice";
import { THEMES } from "./theme-list";

export type ThemeId = (typeof THEMES)[number]["id"];
export type ThemeChoice = "device" | ThemeId;

const deviceQuery = "(prefers-color-scheme: light)";
const listeners = new Set<() => void>();
const stored = new BrowserChoice<ThemeId>(
  "bunnyui.theme",
  THEMES.map(({ id }) => id),
  applyTheme,
);
let device: MediaQueryList | undefined;

export const readThemeChoice = (): ThemeChoice => stored.read();
export const chooseTheme = (next: ThemeChoice): void => stored.choose(next);

function applyTheme(): void {
  const root = document.documentElement;
  const current = readThemeChoice();
  const theme =
    current === "device"
      ? (device ?? matchMedia(deviceQuery)).matches
        ? "light"
        : "dark"
      : current;
  const changed = root.dataset.theme !== theme;
  if (changed) root.dataset.theme = theme;

  const canvas = getComputedStyle(root)
    .getPropertyValue("--color-background-canvas")
    .trim();
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", canvas);

  if (changed) {
    for (const listener of listeners) listener();
  }
}

function syncDevice(): void {
  if (readThemeChoice() === "device") applyTheme();
}

export function startTheme(): void {
  device ??= matchMedia(deviceQuery);
  device.addEventListener("change", syncDevice);
  stored.start();
  applyTheme();
}

export function onThemeChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
