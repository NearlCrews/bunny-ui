import type { SignOutReason } from "../shared/types";

/** Session notices also reach sign-in views whose authenticated stream has closed. */
export function sessionNotices(
  receive: (reason: SignOutReason) => void,
): BroadcastChannel | null {
  if (typeof BroadcastChannel === "undefined") return null;
  const channel = new BroadcastChannel("bunny-ui-session-v1");
  channel.onmessage = (event: MessageEvent<unknown>) => {
    const value = event.data;
    if (
      typeof value !== "object" ||
      value === null ||
      !("type" in value) ||
      value.type !== "signed-out"
    )
      return;
    receive(
      "reason" in value && value.reason === "logout" ? "logout" : "expired",
    );
  };
  return channel;
}
