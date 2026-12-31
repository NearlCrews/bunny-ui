import { minify } from "terser";
import type { Plugin } from "vite";

/** Compact each chunk before the bundler minifies it, which finds more together. License notices stay. */
export function compactChunks(): Plugin {
  return {
    name: "compact-chunks",
    apply: "build",
    renderChunk: {
      order: "post",
      async handler(code) {
        const result = await minify(code, {
          ecma: 2022,
          module: true,
          compress: { passes: 3 },
          format: { comments: "some" },
        });
        return { code: result.code ?? code, map: null };
      },
    },
  };
}
