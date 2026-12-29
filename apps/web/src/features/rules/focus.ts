import { tick } from "svelte";

/**
 * Remove one entry of a list, and keep the keyboard position in that list. The entry that
 * takes its place receives focus, then the one before it, and then the control that adds one.
 */
export async function removeEntry(
  event: { currentTarget: HTMLElement },
  remove: () => void,
): Promise<void> {
  const entry = event.currentTarget.closest("li");
  const list = entry?.parentElement;
  const section = list?.parentElement;
  const index = entry && list ? [...list.children].indexOf(entry) : -1;
  remove();
  await tick();
  const left = list?.isConnected ? list.children : [];
  const next = left[Math.min(index, left.length - 1)];
  // A nested list comes before the button of the entry that contains it.
  const button = [
    ...(next?.querySelectorAll<HTMLElement>("[data-remove]") ?? []),
  ].at(-1);
  (button ?? section?.querySelector<HTMLElement>("[data-add]"))?.focus();
}
