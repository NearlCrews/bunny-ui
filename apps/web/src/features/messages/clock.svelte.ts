import { dateFromMs } from "./thread";

const MINUTE_MS = 60_000;

/** Reactive minute clock so relative times and day dividers stay fresh across midnight. */
export function createMinuteClock(): {
  readonly now: Date;
  dispose: () => void;
} {
  let nowMs = $state(Date.now());
  const now = $derived(dateFromMs(nowMs));
  const timer = setInterval(() => {
    nowMs = Date.now();
  }, MINUTE_MS);
  const onVisibility = (): void => {
    if (document.visibilityState === "visible") nowMs = Date.now();
  };
  document.addEventListener("visibilitychange", onVisibility);
  return {
    get now() {
      return now;
    },
    dispose() {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    },
  };
}
