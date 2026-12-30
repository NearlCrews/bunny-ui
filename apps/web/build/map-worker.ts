import { minify } from "terser";
import type { Plugin } from "vite";

/** Compact the bundled MapLibre worker and retain its license notice. */
export function compactMapWorker(): Plugin {
  return {
    name: "compact-map-worker",
    apply: "build",
    renderChunk: {
      order: "post",
      async handler(code, chunk) {
        if (chunk.name !== "maplibre-gl-worker") return;
        const result = await minify(code, {
          ecma: 2022,
          compress: { passes: 3 },
          format: { comments: "some" },
        });
        return { code: result.code ?? code, map: null };
      },
    },
  };
}
