import type { PreprocessorGroup } from "svelte/compiler";

const VERBATIM = /(<(script|style|pre|textarea)\b[\s\S]*?<\/\2>)/;

/**
 * Svelte keeps the indentation of the source inside a longer text, although a page shows a line
 * break and its indentation as one space. Every line keeps its break, so line numbers stay right.
 */
export function compactMarkupText(code: string): string {
  return code
    .split(VERBATIM)
    .flatMap((part, index) =>
      // A match adds two parts: the element, and its name.
      index % 3 === 0
        ? [part.replace(/\n[ \t]+/g, "\n")]
        : index % 3 === 1
          ? [part]
          : [],
    )
    .join("");
}

export const compactMarkup: PreprocessorGroup = {
  name: "compact-markup",
  markup: ({ content }) => ({ code: compactMarkupText(content) }),
};
