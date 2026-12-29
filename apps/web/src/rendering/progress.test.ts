import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RenderState } from "./contracts";
import {
  controlsUsable,
  FrameProgress,
  initialState,
  isLiveWebGL2,
} from "./progress";

class Context {
  lost = false;
  isContextLost() {
    return this.lost;
  }
}
beforeEach(() => vi.stubGlobal("WebGL2RenderingContext", Context));
afterEach(() => vi.unstubAllGlobals());

describe("production frame acknowledgment", () => {
  it("requires an active actual context and never acknowledges a stale scene", () => {
    expect(isLiveWebGL2({ isContextLost: () => false })).toBe(false);
    expect(controlsUsable(initialState)).toBe(false);
    const states: RenderState[] = [];
    const progress = new FrameProgress((state) => states.push(state));
    progress.frame(1, 4, 10, new Context(), "Initial frame");
    const first = states.at(-1);
    expect(first && controlsUsable(first)).toBe(true);
    progress.request();
    const loading = states.at(-1);
    expect(loading).toMatchObject({
      phase: "loading",
      renderedRevision: 1,
      visibleLinkCount: 4,
    });
    expect(loading && controlsUsable(loading)).toBe(true);
    progress.frame(1, 5_000, 5_000, new Context(), "Stale worker response");
    expect(states).toHaveLength(2);
    progress.frame(2, 0, 5_000, new Context(), "Latest frame", [0]);
    const latest = states.at(-1);
    expect(latest).toMatchObject({
      phase: "ready",
      renderedRevision: 2,
      visibleLinkCount: 0,
    });
    expect(latest && controlsUsable(latest)).toBe(true);
  });
  it("keeps failures terminal until explicit retry and ignores callbacks after disposal", () => {
    const report = vi.fn();
    const progress = new FrameProgress(report);
    const context = new Context();
    context.lost = true;
    progress.frame(1, 4, 10, context, "Lost context");
    progress.frame(1, 4, 10, new Context(), "Late idle");
    progress.request();
    expect(report).toHaveBeenCalledOnce();
    const failed = report.mock.calls[0]?.[0] as RenderState | undefined;
    expect(failed).toEqual(
      expect.objectContaining({ phase: "failed", webgl2: false }),
    );
    expect(failed && controlsUsable(failed)).toBe(false);
    progress.dispose();
    progress.fail("After disposal");
    expect(report).toHaveBeenCalledOnce();
  });
});
