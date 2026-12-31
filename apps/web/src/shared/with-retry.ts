import { ApiError } from "./api";

const PAUSES_MS = [250, 1_000, 2_000];
/** A connection that hangs is not a lost request, and a person must not wait for it again. */
const LATEST_MS = 5_000;

/**
 * Reads again when a request is lost. A browser drops open requests when the network of
 * the computer changes, and a page that asks once would then stay without that part.
 * An answer of the service is final.
 */
export async function withRetry<T>(read: () => Promise<T>): Promise<T> {
  const latest = performance.now() + LATEST_MS;
  for (const pause of PAUSES_MS) {
    try {
      return await read();
    } catch (error) {
      if (error instanceof ApiError || performance.now() > latest) throw error;
      await new Promise((resolve) => setTimeout(resolve, pause));
    }
  }
  return read();
}
