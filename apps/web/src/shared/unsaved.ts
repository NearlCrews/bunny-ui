type TextField = HTMLInputElement | HTMLTextAreaElement;

/** Fields that hold words. A choice is quick to make again, and a search is not kept. */
const TEXT =
  "textarea, input:not([type=checkbox], [type=radio], [type=range], [type=search])";

/**
 * The application keeps the text of a form that says `kept` while its page is
 * closed, and a `sample` is quick to type again. A field out of sight belongs to
 * a choice that the person left, unless its form says `lost`.
 */
function isLost(field: TextField): boolean {
  const text = field.closest<HTMLElement>("[data-text]")?.dataset.text;
  return text ? text === "lost" : !field.closest("[hidden]");
}

/** `data-held` names the pages that keep what is typed here for each other. */
function isHeld(element: Element, target: string | undefined): boolean {
  const pages = element.closest<HTMLElement>("[data-held]")?.dataset.held;
  return (
    pages !== undefined &&
    target !== undefined &&
    (target === pages || target.startsWith(`${pages}/`))
  );
}

/** Whether the open page holds typed text, or a new key, that is lost with it. */
export function createUnsaved(root: string) {
  let fields = new Set<TextField>();
  /** The fields of the form that is on its way to the server. */
  let sent: TextField[] = [];
  return {
    note({ target }: Event): void {
      if (!(target instanceof Element && target.closest(root))) return;
      if (!target.matches(TEXT)) return;
      // A field that left the page was sent, or its text is already lost.
      fields = new Set([...fields].filter((field) => field.isConnected));
      fields.add(target as TextField);
      sent = sent.filter((field) => field !== target);
    },
    submit({ target }: Event): void {
      if (!(target instanceof Element)) return;
      const saved = target.closest("[data-together]") ?? target;
      sent = [...fields].filter((field) => saved.contains(field));
    },
    /**
     * A change was stored or refused. Text that was stored is not lost any more.
     * A form with a wrong field was not sent, so the change was another one.
     */
    written(ok: boolean): void {
      if (ok && !sent.some((field) => field.ariaInvalid === "true"))
        for (const field of sent) fields.delete(field);
      sent = [];
    },
    /**
     * `data-unsaved` marks something that BunnyUI shows only once, or a changed
     * form that waits on another page. `target` is the page that opens next.
     */
    any: (target?: string): boolean =>
      [...fields].some(
        (field) =>
          field.isConnected &&
          field.value &&
          isLost(field) &&
          !isHeld(field, target),
      ) ||
      [...document.querySelectorAll(`${root} [data-unsaved]`)].some(
        (element) => !isHeld(element, target),
      ),
  };
}
