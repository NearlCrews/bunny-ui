import type { RenderState } from "./contracts";
import { NOT_STARTED } from "./messages";

export const initialState: RenderState = {
  phase: "loading",
  webgl2: false,
  message: "The drawing is loading.",
  renderedRevision: 0,
  showsAll: false,
  drawableLinkCount: 0,
  hasOwn: false,
  visibleLinkCount: 0,
  visibleNodeCount: 0,
};

export function controlsUsable(state: RenderState): boolean {
  return (
    state.phase !== "failed" &&
    (state.phase === "ready" || state.renderedRevision > 0)
  );
}

export function isLiveWebGL2(
  context: unknown,
): context is WebGL2RenderingContext {
  return (
    typeof WebGL2RenderingContext !== "undefined" &&
    context instanceof WebGL2RenderingContext &&
    !context.isContextLost()
  );
}

/** What the drawing knows about its lines, for the legend. */
export type LineCounts = Pick<
  RenderState,
  "showsAll" | "drawableLinkCount" | "hasOwn"
>;

export class FrameProgress {
  revision = 1;
  disposed = false;
  failed = false;
  private state = { ...initialState };
  constructor(private readonly report: (state: RenderState) => void) {}
  request(): void {
    if (this.disposed || this.failed) return;
    this.revision += 1;
    this.publish({ phase: "loading", message: "The drawing is updating." });
  }
  frame(
    revision: number,
    links: number,
    nodes: number,
    context: unknown,
    message: string,
    renderedEvidencePatterns?: number[],
    { showsAll, drawableLinkCount, hasOwn }: LineCounts = this.state,
  ): void {
    if (this.disposed || this.failed || revision !== this.revision) return;
    if (!isLiveWebGL2(context)) {
      this.fail(NOT_STARTED);
      return;
    }
    if (
      this.state.phase === "ready" &&
      this.state.renderedRevision === revision &&
      this.state.showsAll === showsAll &&
      this.state.drawableLinkCount === drawableLinkCount &&
      this.state.hasOwn === hasOwn &&
      this.state.visibleLinkCount === links &&
      this.state.visibleNodeCount === nodes &&
      this.state.message === message &&
      this.state.renderedEvidencePatterns?.join(",") ===
        renderedEvidencePatterns?.join(",")
    )
      return;
    this.publish({
      phase: "ready",
      webgl2: true,
      renderedRevision: revision,
      showsAll,
      drawableLinkCount,
      hasOwn,
      visibleLinkCount: links,
      visibleNodeCount: nodes,
      message,
      renderedEvidencePatterns,
    });
  }
  fail(message: string): void {
    if (this.disposed || this.failed) return;
    this.failed = true;
    this.publish({ phase: "failed", webgl2: false, message });
  }
  dispose(): void {
    this.disposed = true;
  }
  private publish(update: Partial<RenderState>): void {
    this.state = { ...this.state, ...update };
    this.report(this.state);
  }
}
