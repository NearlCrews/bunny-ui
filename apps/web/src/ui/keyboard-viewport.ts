/** Keep the active form above a keyboard that resizes only the visual viewport. */
export function fitKeyboardViewport(): (() => void) | undefined {
  const view = window.visualViewport;
  if (!view) return;
  const root = document.documentElement;
  let frame = 0;

  function clear(): void {
    delete root.dataset.keyboardViewport;
    for (const name of ["height", "top", "bottom"])
      root.style.removeProperty(`--keyboard-${name}`);
  }

  const fit = (): void => {
    const active = document.activeElement;
    const bottom = Math.max(
      0,
      root.clientHeight - view.height - view.offsetTop,
    );
    if (view.scale !== 1 || root.clientHeight - view.height <= 1) {
      if (root.hasAttribute("data-keyboard-viewport")) clear();
      return;
    }
    // Keep the viewport in place during a tap on a form action and while the
    // keyboard closes. Pinch zoom always keeps the browser's own layout.
    if (
      !root.hasAttribute("data-keyboard-viewport") &&
      !active?.matches(
        "textarea:not([readonly]), input:not([readonly]), [contenteditable=true]",
      )
    )
      return;
    const height = `${view.height}px`;
    const resized = root.style.getPropertyValue("--keyboard-height") !== height;
    root.dataset.keyboardViewport = "";
    root.style.setProperty("--keyboard-height", height);
    root.style.setProperty("--keyboard-top", `${view.offsetTop}px`);
    root.style.setProperty("--keyboard-bottom", `${bottom}px`);
    if (resized && active?.closest(".app-panel-content, dialog[open]"))
      active.scrollIntoView({ block: "nearest" });
  };

  function schedule(): void {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(fit);
  }

  view.addEventListener("resize", schedule);
  view.addEventListener("scroll", schedule);
  document.addEventListener("focusin", schedule);
  return () => {
    cancelAnimationFrame(frame);
    document.removeEventListener("focusin", schedule);
    view.removeEventListener("scroll", schedule);
    view.removeEventListener("resize", schedule);
    clear();
  };
}
