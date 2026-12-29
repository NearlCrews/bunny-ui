import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RendererState } from "./contracts";
import { FrameProgress, isLiveWebGL2 } from "./progress";

class TestWebGL2Context {
  lost = false;
  isContextLost(): boolean {
    return this.lost;
  }
}

beforeEach(() => {
  vi.stubGlobal("WebGL2RenderingContext", TestWebGL2Context);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("rendered frame acknowledgment", () => {
  it("requires a real context instance rather than a matching method", () => {
    expect(isLiveWebGL2({ isContextLost: () => false })).toBe(false);
    expect(isLiveWebGL2(new TestWebGL2Context())).toBe(true);
    const lost = new TestWebGL2Context();
    lost.lost = true;
    expect(isLiveWebGL2(lost)).toBe(false);
  });

  it("does not acknowledge stale frames or count a requested update as rendered", () => {
    const states: RendererState[] = [];
    const progress = new FrameProgress((state) => states.push(state));
    const context = new TestWebGL2Context();
    progress.frame(1, 4, context, "First frame");
    progress.request();
    expect(states.at(-1)).toMatchObject({
      phase: "loading",
      renderedRevision: 1,
      visibleLinkCount: 4,
    });
    progress.frame(1, 10_000, context, "Stale completion");
    expect(states).toHaveLength(2);
    progress.frame(2, 10_000, context, "Latest frame");
    expect(states.at(-1)).toMatchObject({
      phase: "ready",
      renderedRevision: 2,
      visibleLinkCount: 10_000,
    });
  });

  it("never replaces a failure with ready after another frame", () => {
    const states: RendererState[] = [];
    const progress = new FrameProgress((state) => states.push(state));
    progress.fail("Source update failed");
    progress.frame(1, 10_000, new TestWebGL2Context(), "Later frame");
    progress.request();
    expect(states).toHaveLength(1);
    expect(states[0]?.phase).toBe("failed");
    expect(progress.renderedRevision).toBe(0);
  });

  it("ignores late completions and failures after disposal", () => {
    const report = vi.fn();
    const progress = new FrameProgress(report);
    progress.dispose();
    progress.frame(1, 4, new TestWebGL2Context(), "Late frame");
    progress.fail("Late error");
    expect(report).not.toHaveBeenCalled();
  });
});
