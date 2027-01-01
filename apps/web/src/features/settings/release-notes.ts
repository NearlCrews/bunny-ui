import type { Block } from "../../shared/updates-api";

const TAGS = { heading: "h4", item: "li", paragraph: "p", code: "pre" };

/**
 * Show the notes of a release. They come from outside, so each part becomes text in an
 * element that is made here. The service already checked the links.
 */
export const releaseNotes =
  (blocks: readonly Block[]) =>
  (root: HTMLElement): void => {
    const make = (tag: string, parent: HTMLElement): HTMLElement =>
      parent.appendChild(document.createElement(tag));
    let list: HTMLElement | undefined;
    root.replaceChildren();
    for (const { kind, spans } of blocks) {
      // Items that follow each other are one list.
      list = kind === "item" ? (list ?? make("ul", root)) : undefined;
      const block = make(TAGS[kind], list ?? root);
      if (kind === "code") block.className = "code-block";
      for (const { text, strong, code, href } of spans) {
        const part = make(
          href ? "a" : code ? "code" : strong ? "strong" : "span",
          block,
        );
        part.textContent = text;
        if (href)
          Object.assign(part, { href, target: "_blank", rel: "noreferrer" });
      }
    }
  };
