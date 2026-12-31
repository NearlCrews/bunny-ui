import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { withRetry } from "./with-retry";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

const lost = () => new TypeError("Failed to fetch");

it("reads again after a lost request", async () => {
  const read = vi.fn().mockRejectedValueOnce(lost()).mockResolvedValue("part");
  const result = withRetry(read);
  await vi.runAllTimersAsync();
  await expect(result).resolves.toBe("part");
  expect(read).toHaveBeenCalledTimes(2);
});

it("reads once when the first request arrives", async () => {
  const read = vi.fn().mockResolvedValue("part");
  await expect(withRetry(read)).resolves.toBe("part");
  expect(read).toHaveBeenCalledTimes(1);
});

it("gives the last error after four lost requests", async () => {
  const last = lost();
  const read = vi
    .fn()
    .mockRejectedValueOnce(lost())
    .mockRejectedValueOnce(lost())
    .mockRejectedValueOnce(lost())
    .mockRejectedValue(last);
  const result = expect(withRetry(read)).rejects.toBe(last);
  await vi.runAllTimersAsync();
  await result;
  expect(read).toHaveBeenCalledTimes(4);
});

it("keeps an answer of the service, even a refusal", async () => {
  const refusal = new ApiError(401, "authentication_required", "Sign in.");
  const read = vi.fn().mockRejectedValue(refusal);
  await expect(withRetry(read)).rejects.toBe(refusal);
  expect(read).toHaveBeenCalledTimes(1);
});

it("does not wait again for a connection that hangs", async () => {
  const slow = lost();
  const read = vi.fn(
    () =>
      new Promise<never>((_, reject) => setTimeout(() => reject(slow), 6_000)),
  );
  const result = expect(withRetry(read)).rejects.toBe(slow);
  await vi.runAllTimersAsync();
  await result;
  expect(read).toHaveBeenCalledTimes(1);
});
