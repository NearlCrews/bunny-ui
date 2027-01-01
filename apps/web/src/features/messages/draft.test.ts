import { describe, expect, it } from "vitest";
import {
  dismissRetryNotice,
  editDraft,
  emptyDraft,
  resolveSendAttempt,
} from "./draft";

describe("message draft idempotency", () => {
  it("keeps the lost-answer idempotency key when dismissing a retry notice", () => {
    for (const mode of ["duplicate", "safe"] as const) {
      const initial = {
        ...emptyDraft(),
        sourceId: "fictional-radio",
        text: "Hold at ridge.",
        retryMode: mode,
      };
      // First Send creates an attempt; when the answer is lost, draft.attempt stays set.
      const firstAttempt = resolveSendAttempt(initial, "epoch-1");
      const afterLostAnswer = { ...initial, attempt: firstAttempt };

      // Dismissing the retry notice clears only retryMode and preserves attempt.
      const afterDismiss = dismissRetryNotice(afterLostAnswer);
      expect(afterDismiss.retryMode).toBeNull();
      expect(afterDismiss.attempt).toEqual(firstAttempt);

      // Next Send reuses the exact same idempotency key.
      const secondAttempt = resolveSendAttempt(afterDismiss, "epoch-1");
      expect(secondAttempt.key).toBe(firstAttempt.key);
      expect(secondAttempt).toEqual(firstAttempt);
    }
  });

  it("clears the saved attempt key when the message text or radio changes", () => {
    const initial = {
      ...emptyDraft(),
      sourceId: "fictional-radio",
      text: "Hold at ridge.",
    };
    const firstAttempt = resolveSendAttempt(initial, "epoch-1");
    const afterLostAnswer = { ...initial, attempt: firstAttempt };

    const edited = editDraft(afterLostAnswer, { text: "Hold at bridge." });
    expect(edited.attempt).toBeNull();

    const nextAttempt = resolveSendAttempt(edited, "epoch-1");
    expect(nextAttempt.key).not.toBe(firstAttempt.key);
  });
});
