import { api } from "../../shared/api";
import type { Session } from "../../shared/types";

/** The browsers that can use BunnyUI now, this one first. The service also lists ended ones. */
export async function signedInBrowsers(
  signal: AbortSignal,
): Promise<Session[]> {
  const found: Session[] = [];
  let after: string | undefined;
  do {
    const page = await api.sessions(after, signal);
    found.push(...page.items);
    after = page.next_cursor ?? undefined;
  } while (after);
  return activeBrowsers(found, Date.now());
}

/** The service ends a session that was not used for this long. */
const MAX_IDLE = 30 * 86_400_000;

export const activeBrowsers = (
  sessions: readonly Session[],
  now: number,
): Session[] =>
  sessions
    .filter(
      (item) =>
        !item.revoked_at &&
        Date.parse(item.expires_at) > now &&
        Date.parse(item.last_seen_at) + MAX_IDLE > now,
    )
    .sort((a, b) => Number(b.current) - Number(a.current));

export function browsersLine(count: number, current: boolean): string {
  if (!current) return `${count}`;
  return count === 1 ? "Only this one" : `${count}, including this one`;
}
