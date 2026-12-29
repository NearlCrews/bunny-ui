import { errorMessage, isUnauthorized } from "./api";
import { commandApi } from "./command-api";

/**
 * End the pause of all sending. The answer is empty when sending is on, a
 * sentence when it failed, and `null` when the person has to sign in first.
 */
export async function turnOnSending(
  onexpired: () => void,
): Promise<string | null> {
  try {
    // The state can have changed, and an attempt whose answer was lost can have worked.
    const control = await commandApi.control();
    if (control.paused)
      await commandApi.setControl(
        { ...control, paused: false },
        crypto.randomUUID(),
      );
    return "";
  } catch (failure) {
    if (!isUnauthorized(failure)) return errorMessage(failure);
    onexpired();
    return null;
  }
}
