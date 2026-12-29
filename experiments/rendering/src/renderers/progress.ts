import type { ReportState } from "./contracts";

export function isLiveWebGL2(
  context: unknown,
): context is WebGL2RenderingContext {
  return (
    typeof WebGL2RenderingContext !== "undefined" &&
    context instanceof WebGL2RenderingContext &&
    !context.isContextLost()
  );
}

export class FrameProgress {
  revision = 1;
  renderedRevision = 0;
  visibleLinkCount = 0;
  failed = false;
  disposed = false;

  constructor(private readonly report: ReportState) {}

  request(): void {
    if (this.disposed || this.failed) return;
    this.revision += 1;
    this.report({
      phase: "loading",
      webgl2: false,
      message: "Applying the latest selection to the renderer.",
      renderedRevision: this.renderedRevision,
      visibleLinkCount: this.visibleLinkCount,
    });
  }

  frame(
    revision: number,
    visibleLinkCount: number,
    context: unknown,
    message: string,
  ): void {
    if (this.disposed || this.failed || revision !== this.revision) return;
    if (!isLiveWebGL2(context)) {
      this.fail("An active WebGL2 context is unavailable. Use the node list.");
      return;
    }
    this.renderedRevision = revision;
    this.visibleLinkCount = visibleLinkCount;
    this.report({
      phase: "ready",
      webgl2: true,
      message,
      renderedRevision: revision,
      visibleLinkCount,
    });
  }

  fail(message: string): void {
    if (this.disposed || this.failed) return;
    this.failed = true;
    this.report({
      phase: "failed",
      webgl2: false,
      message,
      renderedRevision: this.renderedRevision,
      visibleLinkCount: this.visibleLinkCount,
    });
  }

  dispose(): void {
    this.disposed = true;
  }
}
