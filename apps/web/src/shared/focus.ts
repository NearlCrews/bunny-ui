import { tick } from "svelte";

export type FocusTarget = () => HTMLElement | null | undefined;

export function elementById(id: string): FocusTarget {
  return () => document.getElementById(id);
}

/** A closed dialog keeps its controls connected but no longer renders them. */
function isRendered(element: Element): boolean {
  return element.isConnected && element.getClientRects().length > 0;
}

export function canHoldFocus(
  element: Element | null | undefined,
): element is HTMLElement {
  return (
    element instanceof HTMLElement &&
    element !== document.body &&
    element !== document.documentElement &&
    isRendered(element) &&
    !element.matches(":disabled") &&
    element.closest("[inert]") === null
  );
}

/**
 * Focus the first usable target, but only when no usable control has focus. A
 * control the person moved to, or an open dialog, always keeps focus.
 */
export function restoreLostFocus(targets: readonly FocusTarget[]): void {
  if (canHoldFocus(document.activeElement)) return;
  for (const target of targets) {
    const element = target();
    if (!canHoldFocus(element)) continue;
    element.focus({ preventScroll: true });
    return;
  }
}

/** The heading of what the panel shows now. A list stays hidden under its item. */
export function pageHeading(): HTMLElement | null {
  const shown = ["mesh-inspector-heading", "page-heading"]
    .map((id) => document.getElementById(id))
    .find((item) => item?.offsetParent);
  return shown ?? document.getElementById("main");
}

/**
 * After going back, focus the link that opened the page before this one. The
 * shell focuses the heading first, and it stays there without such a link.
 */
export async function focusLinkTo(
  href: string,
  scope = ".app-panel-content",
): Promise<void> {
  await tick();
  [...document.querySelectorAll(`${scope} a[href="${CSS.escape(href)}"]`)]
    .find(canHoldFocus)
    ?.focus();
}

/** After a change removed the focused control, focus the heading of the page. */
export async function restoreFocusToHeading(): Promise<void> {
  await tick();
  restoreLostFocus([pageHeading]);
}

/**
 * Run an action that can remove or disable the focused control. Focus moves to
 * a target as soon as the control disappears. A control that was only disabled
 * gets focus back when the action settles.
 */
export async function keepFocus(
  action: () => Promise<void> | void,
  targets: readonly FocusTarget[],
): Promise<void> {
  const active = document.activeElement;
  const previous = canHoldFocus(active) ? active : null;
  const work = action();
  await tick();
  if (previous && !isRendered(previous)) restoreLostFocus(targets);
  await work;
  await tick();
  if (previous) restoreLostFocus([() => previous, ...targets]);
}
