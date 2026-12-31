import { minify } from "terser";
import type { Plugin } from "vite";

/** Compact each chunk before the bundler minifies it, which finds more together. License notices stay. */
export function compactChunks(): Plugin {
  return {
    name: "compact-chunks",
    apply: "build",
    renderChunk: {
      order: "post",
      async handler(code, _chunk, { format }) {
        const result = await minify(code, {
          ecma: 2022,
          // A worker is a classic script.
          module: format === "es",
          compress: { passes: 3 },
          format: { comments: "some" },
        });
        return { code: result.code ?? code, map: null };
      },
    },
  };
}
