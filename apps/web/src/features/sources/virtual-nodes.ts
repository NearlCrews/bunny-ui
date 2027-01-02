import {
  dateTime,
  pluralize,
  sentenceCase,
  shortTime,
} from "../../shared/format";
import type { Publication } from "../../shared/publications-api";
import type {
  VirtualNode,
  VirtualNodeInput,
} from "../../shared/virtual-nodes-api";
import type { Fact } from "./facts";
import { NAME_PORT, nameProblem } from "./publications";

export const PHONE_HOME = "/settings/phone";
export const DEFAULT_PORT = 4403;
export const MAX_APPS = 16;
export const MAX_NAME = 60;

export type VirtualNodeAction = "on" | "off" | "allow" | "end" | "delete";
export type VirtualNodeDraft = Required<VirtualNodeInput>;

export const defaultName = (radio: string): string =>
  `${radio.slice(0, MAX_NAME - 8)} at home`;

/** A new one opens the local network, because a phone cannot connect without it. */
export function virtualNodeDraft(
  node: VirtualNode | null,
  sourceId = "",
  port = DEFAULT_PORT,
): VirtualNodeDraft {
  const settings = node?.settings;
  return {
    name: settings?.name ?? "",
    source_id: settings?.source_id ?? sourceId,
    port: settings?.port ?? port,
    target_node_id: settings?.target_node_id ?? null,
    enabled: settings?.enabled ?? false,
    lan: settings ? settings.lan === true : true,
    tailnet: settings?.tailnet ?? false,
    max_sessions: settings?.max_sessions ?? 8,
    can_send: settings?.can_send ?? true,
  };
}

/** Each virtual node needs its own port, so offer the first one that is free. */
export function freePort(nodes: readonly VirtualNode[]): number {
  const used = new Set(nodes.map((node) => node.settings.port));
  let port = DEFAULT_PORT;
  while (used.has(port)) port += 1;
  return port;
}

export function stateLabel(node: VirtualNode): string {
  const { state = "off", sessions = [] } = node.status ?? {};
  if (state === "listening")
    return sessions.length
      ? `${pluralize(sessions.length, "app")} connected`
      : "Ready for apps";
  return (
    { off: "Off", starting: "Starting", failed: "Cannot accept apps" }[state] ??
    "Not confirmed"
  );
}

/** Say what is wrong and what to do about it. */
export function problemText(node: VirtualNode): string {
  const code = node.status?.code;
  if (!code) return "";
  const port = node.settings.port ?? DEFAULT_PORT;
  return (
    {
      lan_address_not_configured:
        "Phones cannot connect yet, because BunnyUI does not know the address of this computer on your network. The deployment guide shows how to set it. A Tailscale name works without it.",
      tailnet_address_not_configured:
        "Phones cannot connect through Tailscale yet, because BunnyUI does not know the Tailscale address of this computer. The deployment guide shows how to set it.",
      port_in_use: `Another program uses port ${port}. Stop that program, or choose a different port.`,
      port_not_published:
        "Phones on your network can only use the port that the installer opened, which is 4403 unless you chose another one. Choose that port here.",
      address_unavailable:
        "This computer does not have the configured network address now. Check its network connection.",
      session_service_unreported:
        "The part of BunnyUI that phone apps connect to is not responding. Check that every part of BunnyUI is running.",
    }[code] ?? `Port ${port} could not be opened. BunnyUI keeps trying.`
  );
}

/** One line for the list: whether it works, and whether to open its page. */
export function stateLine(
  node: VirtualNode,
  names: readonly Publication[],
): string {
  const label = stateLabel(node);
  if (problemText(node)) return `${label}. Needs a look.`;
  if (node.status?.state !== "listening") return label;
  if (!node.status.radio_ready) return `${label}. The radio is not connected.`;
  return names.some(
    (name) => name.virtual_node_id === node.id && nameProblem(name, true),
  )
    ? `${label}. Its Tailscale name needs a look.`
    : label;
}

/** Exact values for an expert. */
export function nodeFacts(node: VirtualNode, showAddresses: boolean): Fact[] {
  const { settings, status, administration_until: until } = node;
  const addresses = (showAddresses && status?.addresses) || [];
  const listening = status?.state === "listening";
  const facts: Fact[] = addresses.map((address) => ["Open address", address]);
  if (!facts.length)
    facts.push([
      "Port",
      `${settings.port ?? DEFAULT_PORT}${listening ? "" : ", closed"}`,
    ]);
  if (listening)
    facts.push(
      [
        settings.target_node_id ? "Gateway radio" : "Radio",
        status.radio_ready ? "Connected" : "Not connected",
      ],
      ["Radio settings last read", dateTime(status.snapshot_at ?? null)],
    );
  if (!settings.target_node_id)
    facts.push([
      "Settings changes from apps",
      until ? `Allowed until ${shortTime(until, new Date(), true)}` : "Refused",
    ]);
  return facts;
}

/** The apps that are connected now. A viewer does not see their addresses. */
export const appFacts = (node: VirtualNode, showAddresses: boolean): Fact[] =>
  (node.status?.sessions ?? []).map((session, index) => [
    (showAddresses && session.address) || `App ${index + 1}`,
    `${session.ready ? "Connected" : "Loading the radio's data"} since ${dateTime(session.connected_at)}`,
  ]);

/**
 * What a person enters in the app on a phone. The host is empty when BunnyUI cannot
 * know it: inside a container, the port is open on every address.
 */
export function phoneAddresses(
  node: VirtualNode,
  names: readonly Publication[],
  pageHost: string,
): { host: string; port: number }[] {
  const local = (host: string): boolean =>
    /^(127\.|::1$|localhost$)/.test(host.replace(/[[\]]/g, ""));
  const port = node.settings.port ?? DEFAULT_PORT;
  const hosts = (node.status?.addresses ?? [])
    .map((address) => address.slice(0, address.lastIndexOf(":")))
    .filter((host) => !local(host))
    .map((host) =>
      ["0.0.0.0", "[::]"].includes(host)
        ? local(pageHost)
          ? ""
          : pageHost
        : host,
    );
  return [
    ...[...new Set(hosts)].map((host) => ({ host, port })),
    ...names.flatMap(({ virtual_node_id: id, state, status }) =>
      id === node.id && state === "published" && status?.full_name
        ? [{ host: status.full_name, port: NAME_PORT }]
        : [],
    ),
  ];
}

const REQUEST_LABELS: Record<string, string> = {
  broadcast_request: "Request to every radio",
  encrypted_packet: "Message that the app encrypted itself",
  file_transfer: "File transfer",
  invalid_public_key: "Message with an invalid key",
  message_too_long: "Message too long for one packet",
  mqtt_proxy: "MQTT traffic through the app",
  other_sender: "Message in the name of another radio",
  other_target: "Message to another radio",
  own_radio_message: "Message to the radio itself",
  own_radio_request: "Request to the radio itself",
  remote_administration: "Settings of another radio",
  set_config: "Radio settings",
  set_security_config: "Security settings",
  set_module_config: "Module settings",
  set_channel: "Channel",
  set_owner: "Radio name",
  reboot_seconds: "Restart of the radio",
  shutdown_seconds: "Shutdown of the radio",
};

export const requestLabel = (kind: string): string =>
  REQUEST_LABELS[kind] ?? sentenceCase(kind);

/** Who can connect to an enabled endpoint. Its names are unset while nobody could read them. */
export function reach(
  node: VirtualNode,
  names: readonly Publication[] | null,
): string[] {
  const { lan, tailnet } = node.settings;
  return [
    "Apps on the BunnyUI computer",
    ...(lan ? ["Every device on your home network"] : []),
    ...(tailnet ? ["Every device that your Tailscale rules allow"] : []),
    // A new connection has no names yet.
    ...(names || !node.id
      ? []
      : ["Devices that use its Tailscale names, which BunnyUI could not read"]),
    ...(names ?? [])
      .filter((name) => name.virtual_node_id === node.id && name.wanted)
      .map(
        ({ label, web_account }) =>
          `${web_account ? `Only devices of the Tailscale account ${web_account}` : "Devices that your Tailscale rules allow"}, through port ${NAME_PORT} of ${label}`,
      ),
  ];
}
