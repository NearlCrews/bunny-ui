const PACKET_TYPE_LABELS: Record<string, string> = {
  nodeinfo: "Radio info",
  node_info: "Radio info",
  neighborinfo: "Neighbor info",
  text_message_compressed: "Compressed text message",
  admin: "Administration",
  encrypted: "Encrypted packet",
  unknown_port: "Unknown packet type",
  advert: "Advertisement",
  req: "Request",
  txt_msg: "Text message",
  ack: "Acknowledgment",
  grp_txt: "Group text",
  grp_data: "Group data",
  anon_req: "Anonymous request",
  path: "Path update",
  multipart: "Multipart packet",
  control: "Control packet",
  raw_custom: "Custom raw packet",
  contact: "Radio contact",
  local_status: "Local radio status",
  local_identity: "Local radio identity",
};

const EVIDENCE_LABELS: Record<string, string> = {
  local_reception: "Heard by your radio",
  gateway_reported_reception: "Heard by a radio that uses MQTT",
  relayed_reception: "Relayed by another radio",
  reported_neighbor: "Named by a radio as its neighbor",
  traceroute: "From a traceroute",
  retained: "Retained message",
  local_report: "Local radio report",
  traceroute_mqtt: "Traceroute over MQTT",
};

const CONNECTION_LABELS: Record<string, string> = {
  serial: "USB cable",
  ble: "Bluetooth",
  tcp: "Wi-Fi or network",
  mqtt: "MQTT",
  mixed: "Mixed connections",
  unknown: "Unknown connection",
};

export function sentenceCase(value: string): string {
  const spaced = value.replaceAll("_", " ").trim();
  if (!spaced) return value;
  return `${spaced.slice(0, 1).toUpperCase()}${spaced.slice(1)}`;
}

/** The time on the clock of the person, such as 2026-12-28 15:27:03. */
const localTime = new Intl.DateTimeFormat("sv-SE", {
  dateStyle: "short",
  timeStyle: "medium",
});

export function dateTime(value: string | null): string {
  if (!value) return "Never";
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf())
    ? "Unknown"
    : `${localTime.format(parsed)} ${timeZoneName(value)}`;
}

const DAY_MS = 86_400_000;
const time = { hour: "numeric", minute: "2-digit" } as const;
const clockFormat = new Intl.DateTimeFormat("en-US", time);
const monthDayFormat = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
});
const monthDayYearFormat = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
});

/** Regional 12-hour clock time, such as 7:49 PM. */
export function clockTime(at: string): string {
  const date = new Date(at);
  return Number.isNaN(date.valueOf()) ? "Unknown" : clockFormat.format(date);
}

/** Local calendar day label for conversation dividers. */
export function dayLabel(at: string, now: Date): string {
  const date = new Date(at);
  if (Number.isNaN(date.valueOf())) return "Unknown date";
  const sameDay = (a: Date, b: Date): boolean =>
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate();
  if (sameDay(date, now)) return `Today, ${monthDayFormat.format(date)}`;
  const yesterday = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() - 1,
  );
  if (sameDay(date, yesterday))
    return `Yesterday, ${monthDayFormat.format(date)}`;
  return date.getFullYear() === now.getFullYear()
    ? monthDayFormat.format(date)
    : monthDayYearFormat.format(date);
}

/** A time today, a weekday nearby, and a date for more distant times. */
export function shortTime(at: string, now: Date, withTime = false): string {
  const date = new Date(at);
  const today = date.toDateString() === now.toDateString();
  return new Intl.DateTimeFormat("en-US", {
    ...(today
      ? {}
      : Math.abs(now.valueOf() - date.valueOf()) < 6 * DAY_MS
        ? { weekday: "short" }
        : {
            month: "short",
            day: "numeric",
            year:
              date.getFullYear() !== now.getFullYear() ? "numeric" : undefined,
          }),
    ...(today || withTime ? time : {}),
  }).format(date);
}

/** The short name of the browser's time zone at a moment, such as EST. */
export const timeZoneName = (at: string): string =>
  new Intl.DateTimeFormat("en-US", { timeZoneName: "short" })
    .formatToParts(new Date(at))
    .find(({ type }) => type === "timeZoneName")?.value ?? "local time";

export function protocolName(value: string): string {
  return value === "meshtastic"
    ? "Meshtastic"
    : value === "meshcore"
      ? "MeshCore"
      : value;
}

export function signal(value: number | null): string {
  return value === null
    ? "Not reported"
    : `${value >= 0 ? "+" : ""}${value.toFixed(1)} dB`;
}

export function pluralize(
  count: number,
  singular: string,
  plural = `${singular}s`,
): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? singular : plural}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "unknown";
  }
  if (seconds < 0) return "unknown";
  const rounded = Math.round(seconds);
  if (rounded === 0) return "0 seconds";
  if (rounded % 3600 === 0) {
    const hours = rounded / 3600;
    return pluralize(hours, "hour");
  }
  if (rounded % 60 === 0 && rounded < 3600) {
    const minutes = rounded / 60;
    return pluralize(minutes, "minute");
  }
  if (rounded < 60) {
    return pluralize(rounded, "second");
  }
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.floor((rounded % 3600) / 60);
  const remainder = rounded % 60;
  const parts: string[] = [];
  if (hours > 0) parts.push(pluralize(hours, "hour"));
  if (minutes > 0) parts.push(pluralize(minutes, "minute"));
  if (remainder > 0) parts.push(pluralize(remainder, "second"));
  return parts.join(" ");
}

export function packetTypeLabel(value: string): string {
  return PACKET_TYPE_LABELS[value] ?? sentenceCase(value);
}

export function evidenceLabel(value: string): string {
  return EVIDENCE_LABELS[value] ?? sentenceCase(value);
}

export function connectionLabel(value: string): string {
  return CONNECTION_LABELS[value] ?? sentenceCase(value);
}

/** The names that a time zone field offers. */
export const timeZones = (): string[] => Intl.supportedValuesOf("timeZone");

export const localTimeZone = (): string =>
  Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
