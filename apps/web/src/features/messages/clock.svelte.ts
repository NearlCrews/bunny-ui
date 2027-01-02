const MINUTE_MS = 60_000;

/** The time in milliseconds, by the minute, so relative times and day dividers stay fresh across midnight. */
export function createMinuteClock(): { readonly now: number } {
  let now = $state(Date.now());
  $effect(() => {
    const timer = setInterval(() => {
      now = Date.now();
    }, MINUTE_MS);
    const onVisibility = (): void => {
      if (document.visibilityState === "visible") now = Date.now();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  });
  return {
    get now() {
      return now;
    },
  };
}
