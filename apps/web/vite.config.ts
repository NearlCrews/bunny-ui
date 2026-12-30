import { resolve } from "node:path";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import { defineConfig } from "vite";
import { compactMarkup } from "./build/markup-text.ts";
import { compactMapWorker } from "./build/map-worker.ts";
import { compactSigmaShaders } from "./build/shader-text.ts";

// The browser receives the final bundles. Keep license notices and omit build annotations.
const output = { comments: { legal: true, annotation: false } };

export default defineConfig({
  root: import.meta.dirname,
  plugins: [svelte({ preprocess: compactMarkup }), compactSigmaShaders()],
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
    plugins: () => [compactMapWorker()],
    rolldownOptions: { output },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    manifest: true,
    rolldownOptions: { output },
  },
});
