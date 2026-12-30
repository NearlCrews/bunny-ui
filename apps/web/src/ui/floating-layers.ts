function openPopovers(): HTMLDetailsElement[] {
  return [
    ...document.querySelectorAll<HTMLDetailsElement>(
      "details[data-floating-layer][open]",
    ),
  ];
}

/** The popover that contains focus owns Escape, then any open one. */
function escapeOwner(): HTMLDetailsElement | undefined {
  const open = openPopovers();
  return (
    open.findLast((item) => item.contains(document.activeElement)) ?? open[0]
  );
}

/**
 * Dismiss popovers and visible tooltips before Escape reaches a panel or editor.
 */
export function manageFloatingLayers(): () => void {
  const onKeyDown = (event: KeyboardEvent): void => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (document.querySelector("dialog[open]")) return;
    const owner = escapeOwner();
    const tip = owner
      ? undefined
      : [
          ...document.querySelectorAll(
            "[data-tip]:hover, [data-tip]:focus-visible",
          ),
        ].find((item) => {
          const style = getComputedStyle(item, "::after");
          return style.visibility === "visible" && style.display !== "none";
        });
    if (!owner && !tip) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (owner) {
      owner.open = false;
      const summary = owner.querySelector("summary");
      if (summary?.hasAttribute("data-tip"))
        summary.setAttribute("data-tip-dismissed", "");
      summary?.focus();
    } else tip?.setAttribute("data-tip-dismissed", "");
  };
  const onLeave = (event: FocusEvent | PointerEvent): void => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const tip = target.closest("[data-tip-dismissed]");
    if (
      !tip ||
      (event.relatedTarget instanceof Node && tip.contains(event.relatedTarget))
    )
      return;
    if (
      event.type === "focusout"
        ? !tip.matches(":hover")
        : !tip.matches(":focus-visible")
    )
      tip.removeAttribute("data-tip-dismissed");
  };
  const onPointerDown = (event: PointerEvent): void => {
    if (!(event.target instanceof Node)) return;
    for (const item of openPopovers()) {
      // Closing an inline popover moves its neighbors, which would cancel a
      // click on them. A boundary keeps the popover open for the whole group.
      const boundary = item.closest("[data-floating-boundary]") ?? item;
      if (!boundary.contains(event.target)) item.open = false;
    }
  };
  window.addEventListener("keydown", onKeyDown, true);
  window.addEventListener("pointerdown", onPointerDown);
  window.addEventListener("pointerout", onLeave);
  window.addEventListener("focusout", onLeave);
  return () => {
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("pointerdown", onPointerDown);
    window.removeEventListener("pointerout", onLeave);
    window.removeEventListener("focusout", onLeave);
  };
}
