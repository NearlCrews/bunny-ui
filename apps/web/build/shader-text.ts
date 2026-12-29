import type { Plugin } from "vite";

/** Line breaks, and the statements between them. A directive keeps its spaces, which can matter. */
const STATEMENTS = /\\n(?!#)[^"\n\\]*[;{}](?=\\n)/g;

/**
 * Sigma ships its shaders as string literals with escaped line breaks, so the
 * minifier must preserve their comments and indentation. GLSL ignores both,
 * and the spaces around most signs.
 * Every remaining line keeps its break, because directives need one.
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
      // Not around + and -, because "a - -b" needs its space.
      .replace(STATEMENTS, (line) =>
        line.replace(/ *([=*,;{}()<>?:]) */g, "$1"),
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
