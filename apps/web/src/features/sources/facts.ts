import { channelLabel } from "../../shared/channel-names";
import { dateTime, sentenceCase } from "../../shared/format";
import type { MeshSource } from "../../shared/types";
import type { SourceItem } from "./source-item";

export type Fact = readonly [name: string, value: string];
export interface FactGroup {
  title: string;
  facts: Fact[];
  /** What the values do not prove. */
  note?: string;
}

type Health = SourceItem["source"]["health"];

const count = (
  value: number | null | undefined,
  missing = "Not reported",
): string => (value == null ? missing : value.toLocaleString("en-US"));
const seconds = (value: number | null | undefined): string =>
  value == null
    ? "Not measured"
    : `${value.toLocaleString("en-US", { maximumFractionDigits: 3 })} s`;
const time = (value: string | null | undefined): string =>
  value ? dateTime(value) : "Not yet";
const words = (value: string | null | undefined): string =>
  value && /^[a-z][a-z0-9_]{0,79}$/.test(value)
    ? sentenceCase(value.replaceAll("_", " "))
    : "Not reported";

/** Why BunnyUI does not count a report as live. */
const NOT_LIVE: Record<string, string> = {
  configuration_cache_or_pending_probe: "From the memory of the radio",
  firmware_cache_semantics_unverified:
    "The firmware does not say where it came from",
  firmware_synthetic_cache_packet: "Marked by the firmware as old",
  reception_evidence_absent: "No sign that it was received",
  reception_predates_connection: "Older than this connection",
  reception_predates_verification: "Older than the check of the radio",
  reception_time_stale: "Old time",
  reception_time_untrusted: "The time cannot be right",
  reception_transport_unconfirmed: "The path is not confirmed",
  unclassified_metadata_payload: "Unknown content",
};

export function notLive(
  counts: NonNullable<Health>["demotion_counts"],
): Fact[] {
  const facts: Fact[] = [];
  let other = 0;
  for (const [code, value] of Object.entries(counts ?? {})) {
    if (!Number.isSafeInteger(value) || value <= 0) continue;
    if (Object.hasOwn(NOT_LIVE, code))
      facts.push([NOT_LIVE[code] as string, count(value)]);
    else other += value;
  }
  if (other) facts.push(["Other reasons", count(other)]);
  return facts;
}

const delivery = (health: Health, received: string): FactGroup => ({
  title: "Counts",
  facts: [
    [received, count(health?.received)],
    ["Decoded", count(health?.decoded)],
    ["Not decoded", count(health?.opaque)],
    ["Not valid", count(health?.invalid)],
    ["Dropped since the last connection", count(health?.dropped)],
    ["Lost since it was added", count(health?.recorded_loss)],
    ["Waiting to be stored", count(health?.spool_records)],
    [
      "Connected again",
      health?.reconnects == null
        ? count(null)
        : `${count(health.reconnects)} times`,
    ],
  ],
});

const session = (health: Health): Fact[] => [
  ["Last report", time(health?.last_received_at)],
  ["Last checked", time(health?.radio_verified_at)],
  ["Last problem", time(health?.failure_detected_at)],
  ["Slow operations", count(health?.slow_operations, "Not measured")],
  ["Last operation took", seconds(health?.last_operation_seconds)],
];

const reported = (health: Health): Fact[] => [
  ...(health?.code ? [["Reason", words(health.code)] as const] : []),
  ...(health?.note ? [["Note", health.note] as const] : []),
];

const channelList = (
  channels: readonly number[] | null | undefined,
  health: Health,
): string =>
  (channels ?? [])
    .filter((channel) => Number.isInteger(channel) && channel >= 0)
    .filter((channel) => channel <= 7)
    .slice(0, 8)
    .map((channel) => channelLabel(channel, health?.radio_channel_names))
    .join(", ");

function address(item: SourceItem): string {
  if (item.kind === "server") {
    const { hostname, port, tls } = item.source.settings;
    return `${hostname}:${port ?? (tls === false ? 1883 : 8883)}`;
  }
  const { transport, endpoint, port } = item.source.settings;
  return transport === "tcp"
    ? `${endpoint}:${port ?? (item.kind === "meshcore" ? 5000 : 4403)}`
    : endpoint;
}

const HEARS: Record<string, string> = {
  companion:
    "Packets with their signal values, and the contacts of the radio. This is a part of the mesh",
  repeater_log: "Packets from its log. Signal values stay unknown",
  repeater_status: "Its own health. No packets, links, or signal values",
};
const RECEIVED: Record<string, string> = {
  companion: "Packets received",
  repeater_log: "Log lines received",
  repeater_status: "Health reports received",
};

/** Everything that BunnyUI knows about a connection, in groups. */
export function sourceFacts(
  item: SourceItem,
  networkName: string,
): FactGroup[] {
  const { source, kind } = item;
  const { health } = source;
  const general: Fact[] = [
    ["Address", address(item)],
    ["Mesh group", networkName],
    ["Version of these settings", count(source.revision)],
    ["ID in BunnyUI", source.id],
  ];
  if (kind === "server") {
    const { settings } = source;
    return [
      {
        title: "Connection",
        facts: [
          ...reported(health),
          ["Last report", time(health?.last_received_at)],
          ...general,
          [
            "Encryption",
            settings.tls === false
              ? "Off. Anyone along the way can read everything"
              : "On, and the server is checked",
          ],
          ["Sign-in", source.credentials_set ? "Saved" : "None"],
          ["Topics", settings.topics.join(", ")],
          ["Name at the server", source.client_id],
        ],
        note: "BunnyUI only listens here. It never sends anything to this server.",
      },
      {
        ...delivery(health, "Reports received"),
        note: "These count every delivery, also repeats and stored reports. They do not count packets of the mesh.",
      },
    ];
  }
  const { settings } = source;
  const radio: FactGroup = {
    title: "Radio",
    facts: [
      ...reported(health),
      [
        kind === "meshcore" ? "Expected public key" : "Expected ID",
        kind === "meshcore"
          ? source.settings.expected_public_key
          : source.settings.expected_node_id,
      ],
      ["Answered last", health?.radio_node_id ?? "None yet"],
      ["Firmware", health?.radio_firmware ?? "Not known yet"],
      ...(kind === "meshtastic"
        ? [
            [
              "Channels it shares on its own MQTT server",
              channelList(health?.mqtt_uplink_channels, health) ||
                "None reported",
            ] as const,
          ]
        : []),
      ...(kind === "meshcore"
        ? [["BunnyUI hears", HEARS[source.settings.source_type] ?? ""] as const]
        : []),
      ...session(health),
      ...general,
      ...(settings.transport === "serial"
        ? [["Speed", `${settings.baudrate ?? 115200} baud`] as const]
        : []),
      [
        "Longest wait for one request to the radio",
        seconds(settings.operation_timeout_seconds ?? 15),
      ],
      [
        "Longest wait for the radio to answer a check",
        seconds(settings.handshake_timeout_seconds ?? 90),
      ],
      [
        "Reports stored each second",
        `Up to ${settings.ingress_per_second ?? 100}`,
      ],
    ],
    note: "The time of an operation says nothing about the radio signal. What the radio had in its memory does not count as live.",
  };
  if (kind === "meshcore")
    return [
      {
        ...radio,
        note: "BunnyUI only listens to MeshCore. It sends nothing, and reads no messages or passwords.",
      },
      delivery(
        health,
        RECEIVED[source.settings.source_type] ?? "Reports received",
      ),
    ];
  const reasons = notLive(health?.demotion_counts);
  const groups: FactGroup[] = [
    radio,
    delivery(health, "Reports received"),
    {
      title: "Reports that do not count as live",
      facts: [
        ...reasons,
        ["The same settings again", count(health?.snapshot_suppressed)],
        ["Empty settings", count(health?.unusable_snapshots)],
        ["Last check began", time(health?.probe_started_at)],
        ["Last check took", seconds(health?.probe_duration_seconds)],
      ],
      note: `${
        health?.demotion_counts == null
          ? "The connection has not reported these counts."
          : reasons.length
            ? ""
            : "Every report of this connection counts as live."
      } BunnyUI keeps these reports. They say nothing about lost packets.`.trim(),
    },
  ];
  const proxy = health?.mqtt_proxy_state;
  if (
    source.settings.mqtt_command_radio ||
    source.settings.mqtt_proxy_enabled ||
    (proxy && proxy !== "disabled")
  ) {
    groups.push({
      title: "Requests over MQTT",
      facts: [
        ["Server connection", words(proxy)],
        ...(health?.mqtt_proxy_code
          ? [
              [
                "Reason of the server connection",
                words(health.mqtt_proxy_code),
              ] as const,
            ]
          : []),
        [
          "Channels that can send",
          channelList(health?.mqtt_command_channels, health) || "None reported",
        ],
        ...(health?.mqtt_command_reason
          ? [
              [
                "Reason of the channels",
                words(health.mqtt_command_reason),
              ] as const,
            ]
          : []),
      ],
      note: "This does not prove that a message reached another gateway or radio.",
    });
  }
  return groups;
}

/** What everybody may know about a connection. */
export const publicFacts = (source: MeshSource): FactGroup => ({
  title: "Connection",
  facts: [
    ["Can", source.capabilities.join(", ") || "Not declared"],
    ["ID in BunnyUI", source.id],
  ],
});
