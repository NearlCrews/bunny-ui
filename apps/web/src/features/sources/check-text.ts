import { sentenceCase } from "../../shared/format";
import type { SourceCheck } from "../../shared/sources-api";

/** What a test of the server proves, and what it does not. */
export function checkText(check: SourceCheck, revision: number): string {
  if (check.revision !== revision)
    return "This test used other settings. Test the connection again.";
  switch (check.state) {
    case "queued":
      return "The test is waiting for its turn.";
    case "succeeded":
      return "The server accepts the sign-in and the topics. This says nothing about a radio.";
    case "failed":
      return `The test failed. Check the server, the sign-in, the topics, and the encryption.${check.code ? ` Reason: ${sentenceCase(check.code)}.` : ""}`;
    case "expired":
      return "The test did not run in time. Try again.";
    case "superseded":
      return "The settings changed during the test. Test the connection again.";
    default:
      return "The result is unknown. Test the connection again.";
  }
}
