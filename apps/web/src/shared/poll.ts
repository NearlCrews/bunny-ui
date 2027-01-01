/** A service that does not answer is asked this rarely in the end. */
const SLOWEST_MS = 30_000;

export type PollResult = "again" | "failed" | "done";

/**
 * Reads at once, and then again after each answer until one is the last. A hidden page
 * asks nothing and reads when it is shown again. Each failure in a row doubles the wait.
 */
export function startPolling(
  read: () => Promise<PollResult>,
  intervalMs: number,
): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let reading = false;
  let ended = false;
  let failures = 0;

  function wait(): void {
    clearTimeout(timer);
    if (!ended && !reading && !document.hidden)
      timer = setTimeout(
        () => void run(),
        Math.min(intervalMs * 2 ** failures, SLOWEST_MS),
      );
  }

  async function run(): Promise<void> {
    clearTimeout(timer);
    if (ended || reading) return;
    reading = true;
    const result = await read();
    reading = false;
    failures = result === "failed" ? failures + 1 : 0;
    if (result === "done") stop();
    else wait();
  }

  function visible(): void {
    if (document.hidden) clearTimeout(timer);
    else void run();
  }

  function stop(): void {
    ended = true;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", visible);
  }

  document.addEventListener("visibilitychange", visible);
  void run();
  return stop;
}
