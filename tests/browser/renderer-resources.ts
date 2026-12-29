import { expect, type Page } from "@playwright/test";

declare global {
  interface Window {
    graphicsContexts: WebGL2RenderingContext[];
  }
}

/** Record every WebGL2 context, also those whose canvas has left the page. Call it first. */
export async function recordGraphics(page: Page): Promise<void> {
  await page.addInitScript(() => {
    window.graphicsContexts = [];
    const original = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (
      this: HTMLCanvasElement,
      ...args: unknown[]
    ) {
      const context = Reflect.apply(original, this, args);
      if (
        context instanceof WebGL2RenderingContext &&
        !window.graphicsContexts.includes(context)
      )
        window.graphicsContexts.push(context);
      return context;
    } as typeof original;
  });
}

const workerKind = (url: string) =>
  /\/(maplibre-gl-worker|layout\.worker)-[^/]+\.js$/.exec(url)?.[1] ?? url;

/**
 * Require that only the shown renderer holds a graphics context and workers. A canvas count
 * cannot show this, because a released renderer and a leaked one both leave the page.
 */
export async function expectRendererResources(
  page: Page,
  shown: "map" | "topology" | null,
  topologyWorkers = 1,
): Promise<void> {
  const layoutWorkers = shown === "topology" ? topologyWorkers : 0;
  await expect
    .poll(async () => ({
      workers: [
        ...new Set(page.workers().map((item) => workerKind(item.url()))),
      ],
      layoutWorkers: page
        .workers()
        .filter((item) => workerKind(item.url()) === "layout.worker").length,
      contexts: await page.evaluate(
        () =>
          window.graphicsContexts.filter((context) => !context.isContextLost())
            .length,
      ),
    }))
    .toEqual({
      workers:
        shown === "map"
          ? ["maplibre-gl-worker"]
          : layoutWorkers > 0
            ? ["layout.worker"]
            : [],
      layoutWorkers,
      contexts: shown ? 1 : 0,
    });
}
