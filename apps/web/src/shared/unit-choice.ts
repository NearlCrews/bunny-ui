import { createSubscriber } from "svelte/reactivity";
import { BrowserChoice } from "./browser-choice";
import { type UnitChoice, type UnitSystem, type Units, unitsOf } from "./units";

const listeners = new Set<() => void>();
const changed = (): void => {
  for (const listener of listeners) listener();
};
const stored = new BrowserChoice<UnitSystem>(
  "bunnyui.units",
  ["imperial", "metric"],
  changed,
);

export const chooseUnits = (next: UnitChoice): void => stored.choose(next);

export function startUnits(): void {
  stored.start();
  window.addEventListener("languagechange", changed);
}

export function onUnitsChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The units now, for code that listens to changes itself. */
export const readUnits = (): Units =>
  unitsOf(stored.read(), navigator.language);

const follow = createSubscriber(onUnitsChange);

/** The choice, for a view. The view changes with it. */
export function liveUnitChoice(): UnitChoice {
  follow();
  return stored.read();
}

/** The units, for a view. The view changes with them. */
export function liveUnits(): Units {
  follow();
  return readUnits();
}
