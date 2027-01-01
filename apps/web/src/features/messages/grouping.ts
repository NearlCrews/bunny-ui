import type { Message } from "../../shared/messages-api";

/** Consecutive incoming messages from the same sender within 5 minutes share one header. */
export const GROUP_WINDOW_MS = 5 * 60_000;

export interface ThreadRow {
  message: Message;
  dayKey: string;
  showDayDivider: boolean;
  showUnreadDivider: boolean;
  grouped: boolean;
}

export function localDayKey(at: string): string {
  const date = new Date(at);
  if (Number.isNaN(date.valueOf())) return "unknown";
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

export function buildThreadRows(
  messages: readonly Message[],
  options: {
    firstUnreadId?: string | undefined;
    chainFocused?: boolean;
  } = {},
): ThreadRow[] {
  const { firstUnreadId, chainFocused = false } = options;
  const rows: ThreadRow[] = [];
  let previous: Message | null = null;
  let previousDay = "";

  for (const message of messages) {
    const dayKey = localDayKey(message.at);
    const showDayDivider = dayKey !== previousDay;
    const showUnreadDivider =
      firstUnreadId !== undefined && message.id === firstUnreadId;

    const delta =
      previous !== null ? Date.parse(message.at) - Date.parse(previous.at) : -1;
    const grouped =
      !chainFocused &&
      !showDayDivider &&
      !showUnreadDivider &&
      !message.outgoing &&
      !message.answers_packet &&
      previous !== null &&
      !previous.outgoing &&
      previous.sender.id === message.sender.id &&
      delta >= 0 &&
      delta <= GROUP_WINDOW_MS;

    rows.push({
      message,
      dayKey,
      showDayDivider,
      showUnreadDivider,
      grouped,
    });
    previous = message;
    previousDay = dayKey;
  }

  return rows;
}
