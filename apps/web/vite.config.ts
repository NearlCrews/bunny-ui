import { resolve } from "node:path";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import { defineConfig } from "vite";
import { compactChunks } from "./build/compact-chunks.ts";
import { compactMarkup } from "./build/markup-text.ts";
import { compactSigmaShaders } from "./build/shader-text.ts";
import { dropSlotFlags } from "./build/slot-flags.ts";

// The browser receives the final bundles. Keep license notices and omit build annotations.
const output = { comments: { legal: true, annotation: false } };

export default defineConfig({
  root: import.meta.dirname,
  plugins: [
    svelte({ preprocess: compactMarkup }),
    dropSlotFlags(),
    compactSigmaShaders(),
    compactChunks(),
  ],
  server: {
    host: "127.0.0.1",
    port: 4174,
    strictPort: true,
    fs: { allow: [resolve(import.meta.dirname, "../..")] },
    proxy: {
      "/api": "http://127.0.0.1:4180",
      "/healthz": "http://127.0.0.1:4180",
      "/readyz": "http://127.0.0.1:4180",
    },
  },
  preview: { host: "127.0.0.1", port: 4174, strictPort: true },
  worker: {
    plugins: () => [compactChunks()],
    rolldownOptions: { output },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    manifest: true,
    // The page has no preload links, and lazy features fall back to an ordinary preload.
    modulePreload: { polyfill: false },
    rolldownOptions: { output },
  },
});
