import type { Page } from "@playwright/test";
import { createServer, type ViteDevServer } from "vite";

/** Serves the renderer's own source to one fixture, without the application. */
export async function serveFixture(name: string): Promise<ViteDevServer> {
  const server = await createServer({
    configFile: false,
    cacheDir: `.cache/bunny-ui/${name}-vite`,
    optimizeDeps: { entries: [`tests/browser/${name}-fixture.ts`] },
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
  });
  await server.listen();
  return server;
}

/** Opens the page of a fixture, and refuses every other address. */
export async function openFixture(
  page: Page,
  server: ViteDevServer,
  name: string,
  theme = "light",
): Promise<void> {
  const origin = server.resolvedUrls?.local[0];
  if (!origin) throw new Error("The isolated Vite server has no local URL");
  await page.route("**/*", (route) =>
    route.request().url().startsWith(origin) ? route.continue() : route.abort(),
  );
  await page.route(`**/${name}.html`, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html data-theme="${theme}"><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0}#map{position:absolute;inset:0}#sheet{position:absolute;inset:auto 0 0;background:white}</style></head><body><script type="module" src="/tests/browser/${name}-fixture.ts"></script></body></html>`,
    }),
  );
  await page.goto(new URL(`/${name}.html`, origin).href);
}
