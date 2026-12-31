import type { Plugin } from "vite";

/**
 * Statements on lines of their own. A directive needs its line and its spaces, and a comment
 * would swallow the statement after it.
 */
const STATEMENTS = /(?:\\n(?!#)(?:(?!\/\/)[^"\n\\])*[;{}])+(?=\\n)/g;

/**
 * Sigma ships its shaders as string literals with escaped line breaks, so the
 * minifier must preserve their comments, indentation, and line breaks. GLSL
 * ignores them between statements, and the spaces around most signs.
 */
export function compactShaderText(code: string): string {
  return (
    code
      .replace(/(?:\\n[ \t]*\/\/(?:(?!\\n)[^"\n])*)+(?=\\n)/g, "")
      // A comment after code. An address such as https:// is not one.
      .replace(
        /(\\n(?:(?!\\n|\/\/)[^"\n])*(?<![: \t]))[ \t]*\/\/(?:(?!\\n)[^"\n])*(?=\\n)/g,
        "$1",
      )
      .replace(/(?:\\n[ \t]*)+(?=\\n)/g, "")
      .replace(/\\n[ \t]+/g, "\\n")
      .replace(
        STATEMENTS,
        (lines) =>
          "\\n" +
          lines
            .replaceAll("\\n", "")
            .replace(/ *([=*/%&|,;{}()<>?:]) */g, "$1")
            // Not beside another sign, because "a - -b" needs its space.
            .replace(/(?<![-+ ]) ([-+]) (?![-+ ])/g, "$1"),
      )
  );
}

export function compactSigmaShaders(): Plugin {
  return {
    name: "compact-sigma-shaders",
    apply: "build",
    transform: {
      filter: { id: /\/node_modules\/sigma\/.*\.js$/ },
      handler: (code) => ({ code: compactShaderText(code), map: null }),
    },
  };
}
