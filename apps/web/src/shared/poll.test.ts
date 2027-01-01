import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type PollResult, startPolling } from "./poll";

const page = { hidden: false, show: () => {} };

beforeEach(() => {
  vi.useFakeTimers();
  page.hidden = false;
  vi.stubGlobal("document", {
    get hidden() {
      return page.hidden;
    },
    addEventListener: (_: string, listener: () => void) => {
      page.show = listener;
    },
    removeEventListener: () => {
      page.show = () => {};
    },
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function show(hidden: boolean): void {
  page.hidden = hidden;
  page.show();
}

it("asks until the last answer", async () => {
  const read = vi
    .fn<() => Promise<PollResult>>()
    .mockResolvedValueOnce("again")
    .mockResolvedValue("done");
  startPolling(read, 1_000);
  await vi.advanceTimersByTimeAsync(999);
  expect(read).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(read).toHaveBeenCalledTimes(2);
});

it("rests while the page is hidden, and reads when it is shown", async () => {
  const read = vi.fn<() => Promise<PollResult>>().mockResolvedValue("again");
  const stop = startPolling(read, 1_000);
  await vi.advanceTimersByTimeAsync(0);
  show(true);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(read).toHaveBeenCalledTimes(1);
  show(false);
  expect(read).toHaveBeenCalledTimes(2);
  stop();
  await vi.advanceTimersByTimeAsync(60_000);
  show(false);
  expect(read).toHaveBeenCalledTimes(2);
});

it("waits longer after each failure, and is quick again after an answer", async () => {
  const read = vi
    .fn<() => Promise<PollResult>>()
    .mockResolvedValueOnce("failed")
    .mockResolvedValueOnce("failed")
    .mockResolvedValue("again");
  const stop = startPolling(read, 1_000);
  await vi.advanceTimersByTimeAsync(2_000);
  expect(read).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(3_999);
  expect(read).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(read).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(1_000);
  expect(read).toHaveBeenCalledTimes(4);
  stop();
});
