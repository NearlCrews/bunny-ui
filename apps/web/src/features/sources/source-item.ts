import {
  type DirectSource,
  type DirectSourceInput,
  directSourcesApi,
} from "../../shared/direct-sources-api";
import {
  type MeshCoreSource,
  type MeshCoreSourceInput,
  meshcoreSourcesApi,
} from "../../shared/meshcore-sources-api";
import {
  type MqttSource,
  type MqttSourceInputWritable,
  type Network,
  sourcesApi,
} from "../../shared/sources-api";
import type { Attempt } from "./save";

/** One configured connection of any kind. */
export type SourceItem =
  | { kind: "meshtastic"; source: DirectSource }
  | { kind: "meshcore"; source: MeshCoreSource }
  | { kind: "server"; source: MqttSource };

export type RadioItem = Exclude<SourceItem, { kind: "server" }>;
export type RadioKind = RadioItem["kind"];

export type SourceBody =
  DirectSourceInput | MeshCoreSourceInput | MqttSourceInputWritable;

export interface Configured {
  items: SourceItem[];
  networks: Network[];
}

export async function readConfigured(signal: AbortSignal): Promise<Configured> {
  const [direct, meshcore, servers, networks] = await Promise.all([
    directSourcesApi.sources(signal),
    meshcoreSourcesApi.sources(signal),
    sourcesApi.sources(signal),
    sourcesApi.networks(signal),
  ]);
  return {
    items: [
      ...direct.map((source) => ({ kind: "meshtastic" as const, source })),
      ...meshcore.map((source) => ({ kind: "meshcore" as const, source })),
      ...servers.map((source) => ({ kind: "server" as const, source })),
    ],
    networks,
  };
}

/** Stores a new connection, or the change of one. */
export function writeSource(
  kind: SourceItem["kind"],
  { id, body, key }: Attempt<SourceBody>,
  signal: AbortSignal,
) {
  if (kind === "server") {
    const input = body as MqttSourceInputWritable;
    return id
      ? sourcesApi.updateSource(id, input, key, signal)
      : sourcesApi.createSource(input, key, signal);
  }
  if (kind === "meshcore") {
    const input = body as MeshCoreSourceInput;
    return id
      ? meshcoreSourcesApi.update(id, input, key, signal)
      : meshcoreSourcesApi.create(input, key, signal);
  }
  const input = body as DirectSourceInput;
  return id
    ? directSourcesApi.update(id, input, key, signal)
    : directSourcesApi.create(input, key, signal);
}

/** The stored settings with the connection turned on or off. */
export const turned = ({ source }: SourceItem, enabled: boolean): SourceBody =>
  ({
    ...source.settings,
    enabled,
    revision: source.revision,
  }) as SourceBody;

/** What was just stored, until the next read brings the state that follows. */
export function withSaved(
  items: readonly SourceItem[],
  id: string,
  revision: number,
  body: SourceBody,
): SourceItem[] {
  const {
    credentials,
    revision: _,
    ...settings
  } = body as MqttSourceInputWritable;
  return items.map((item) =>
    item.source.id === id
      ? ({
          ...item,
          source: {
            ...item.source,
            ...(credentials ? { credentials_set: true } : {}),
            revision,
            settings: { ...item.source.settings, ...settings },
          },
        } as SourceItem)
      : item,
  );
}

/** A read that began before a change must not bring the old settings back. */
export function newest(
  read: readonly SourceItem[],
  known: readonly SourceItem[],
): SourceItem[] {
  return read.map((item) => {
    const mine = known.find(({ source }) => source.id === item.source.id);
    return mine && mine.source.revision > item.source.revision ? mine : item;
  });
}

export const protocolOf = (kind: SourceItem["kind"]) =>
  kind === "meshcore" ? "meshcore" : "meshtastic";

export const networksFor = (
  kind: SourceItem["kind"],
  networks: readonly Network[],
): Network[] =>
  networks.filter(
    ({ protocol = "meshtastic" }) => protocol === protocolOf(kind),
  );

const WAYS: Record<string, string> = {
  serial: "on USB",
  tcp: "on your network",
  ble: "over Bluetooth",
};
const MODES: Record<string, string> = {
  companion: "MeshCore radio",
  repeater_log: "MeshCore repeater with a packet log",
  repeater_status: "MeshCore repeater without a packet log",
};

/** What the connection is, in one line. */
export function sourceKind(item: SourceItem): string {
  if (item.kind === "server")
    return "MQTT server that BunnyUI reads, without a radio";
  const { transport } = item.source.settings;
  const what =
    item.kind === "meshcore"
      ? (MODES[item.source.settings.source_type] ?? "MeshCore")
      : "Meshtastic radio";
  return `${what} ${WAYS[transport] ?? ""}`.trim();
}
